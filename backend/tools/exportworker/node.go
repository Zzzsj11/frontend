package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"golang.org/x/time/rate"
	"hash/crc32"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

type packageRequest struct {
	Assets   []source
	Markdown string
	Parts    []string
	Limit    int64
}
type nodeEvent struct {
	Count          int
	Read, Uploaded int64
	CRC32          *uint32 `json:",omitempty"`
	Sizes          []int64
	ETags          []string
	Error          string
}
type nodeAccess struct {
	BucketHost, Prefix string
}
type nodeService struct {
	bandwidth *rate.Limiter
	access    map[string]nodeAccess
	busy      chan struct{}
	client    *http.Client
}

func privateHTTP() *http.Client {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.Proxy = nil
	tr.ResponseHeaderTimeout = 30 * time.Second
	tr.DisableCompression = true
	return &http.Client{Transport: tr, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

func (a nodeAccess) permits(raw string) bool {
	u, err := url.Parse(raw)
	return err == nil && u.Scheme == "https" && u.Host == a.BucketHost && u.User == nil && u.Fragment == "" && strings.HasPrefix(u.Path, "/"+a.Prefix+"/") && safeMember(strings.TrimPrefix(u.Path, "/"))
}

type pacedBody struct {
	io.ReadCloser
	ctx     context.Context
	limiter *rate.Limiter
}

func (b pacedBody) Read(p []byte) (int, error) {
	n, err := b.ReadCloser.Read(p[:min(len(p), b.limiter.Burst())])
	if waitErr := b.limiter.WaitN(b.ctx, n); waitErr != nil {
		return 0, waitErr
	}
	return n, err
}
func (n *nodeService) source(ctx context.Context, a nodeAccess, raw string) (*http.Response, error) {
	res, err := n.openSource(ctx, a, raw)
	if err == nil && n.bandwidth != nil {
		res.Body = pacedBody{res.Body, ctx, n.bandwidth}
	}
	return res, err
}
func (n *nodeService) openSource(ctx context.Context, a nodeAccess, raw string) (*http.Response, error) {
	if a.permits(raw) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, raw, nil)
		if err != nil {
			return nil, err
		}
		res, err := n.client.Do(req)
		if err != nil {
			return nil, errors.New("OSS read failed")
		}
		if res.StatusCode != 200 {
			res.Body.Close()
			return nil, fmt.Errorf("OSS read status %d", res.StatusCode)
		}
		return res, nil
	}
	// Only the caller may authorize private OSS access. Historical sources use the public address filter.
	u, err := url.Parse(raw)
	if err != nil || strings.HasSuffix(strings.ToLower(u.Hostname()), ".aliyuncs.com") {
		return nil, errors.New("unapproved object URL")
	}
	public := privateHTTP()
	tr := public.Transport.(*http.Transport)
	tr.DialContext = publicDial
	defer tr.CloseIdleConnections()
	return (storage{public: public}).get(ctx, raw)
}

func (n *nodeService) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != "POST" || (r.URL.Path != "/package" && r.URL.Path != "/fetch") {
		http.NotFound(w, r)
		return
	}
	if r.TLS == nil || len(r.TLS.VerifiedChains) == 0 {
		http.Error(w, "client identity required", 403)
		return
	}
	a, ok := n.access[r.TLS.VerifiedChains[0][0].Subject.CommonName]
	if !ok {
		http.Error(w, "unknown caller", 403)
		return
	}
	select {
	case n.busy <- struct{}{}:
		defer func() { <-n.busy }()
	default:
		http.Error(w, "busy", 429)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Hour)
	defer cancel()
	r = r.WithContext(ctx)
	var p packageRequest
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16<<20)).Decode(&p); err != nil || p.Limit <= 0 || p.Limit > 160000<<20 {
		http.Error(w, "invalid manifest", 400)
		return
	}
	if r.URL.Path == "/fetch" {
		if len(p.Assets) != 1 {
			http.Error(w, "invalid archive", 400)
			return
		}
		res, err := n.source(r.Context(), a, p.Assets[0].URL)
		if err != nil {
			http.Error(w, "archive unavailable", 502)
			return
		}
		defer res.Body.Close()
		if res.ContentLength < 0 || res.ContentLength > p.Limit {
			http.Error(w, "invalid archive length", 502)
			return
		}
		w.Header().Set("Content-Length", fmt.Sprint(res.ContentLength))
		w.WriteHeader(200)
		io.CopyN(w, res.Body, res.ContentLength)
		return
	}
	names := map[string]bool{"prompts.md": true}
	for _, s := range p.Assets {
		if !safeMember(s.Name) || len(s.Name) > 65535 || names[s.Name] {
			http.Error(w, "invalid member", 400)
			return
		}
		names[s.Name] = true
	}
	if int64(len(p.Parts)) != (p.Limit+partSize-1)/partSize || len(p.Parts) > maxMultipartParts {
		http.Error(w, "invalid parts", 400)
		return
	}
	for _, part := range p.Parts {
		if !a.permits(part) {
			http.Error(w, "invalid destination", 400)
			return
		}
	}
	w.Header().Set("Content-Type", "application/x-ndjson")
	w.WriteHeader(200)
	controller := http.NewResponseController(w)
	if controller.Flush() != nil {
		return
	}
	enc := json.NewEncoder(w)
	emit := func(e nodeEvent) error {
		if err := enc.Encode(e); err != nil {
			return err
		}
		return controller.Flush()
	}
	if err := n.pack(r.Context(), a, p, emit); err != nil {
		_ = emit(nodeEvent{Error: "package transfer failed"})
	}
}

type partWriter struct {
	ctx         context.Context
	client      *http.Client
	urls, tags  []string
	pending     chan partResult
	buf, spare  bytes.Buffer
	size, limit int64
}

type partResult struct {
	tag    string
	buffer bytes.Buffer
	err    error
}

// Only the pack goroutine mutates the receipt and owns the next writable buffer.
func (w *partWriter) wait() error {
	if w.pending == nil {
		return nil
	}
	result := <-w.pending
	w.pending = nil
	w.spare = result.buffer
	w.spare.Reset()
	if result.err == nil {
		w.tags = append(w.tags, result.tag)
	}
	return result.err
}

func (w *partWriter) flush() error {
	if err := w.wait(); err != nil {
		return err
	}
	if w.buf.Len() == 0 {
		return nil
	}
	if len(w.tags) >= len(w.urls) {
		return errors.New("missing upload part")
	}
	target := w.urls[len(w.tags)]
	block := w.buf
	w.buf, w.spare = w.spare, bytes.Buffer{}
	done := make(chan partResult, 1)
	w.pending = done
	go func() {
		tag, err := w.upload(target, block.Bytes())
		done <- partResult{tag, block, err}
	}()
	return nil
}

func (w *partWriter) upload(target string, data []byte) (string, error) {
	req, err := http.NewRequestWithContext(w.ctx, "PUT", target, bytes.NewReader(data))
	if err != nil {
		return "", err
	}
	res, err := w.client.Do(req)
	if err != nil {
		return "", errors.New("part upload failed")
	}
	defer res.Body.Close()
	tag := res.Header.Get("ETag")
	if res.StatusCode != 200 || tag == "" {
		return "", fmt.Errorf("part rejected: %d", res.StatusCode)
	}
	return tag, nil
}
func (w *partWriter) Write(data []byte) (int, error) {
	if int64(len(data)) > w.limit-w.size {
		return 0, errors.New("archive exceeds limit")
	}
	written := 0
	for len(data) > 0 {
		n := min(len(data), partSize-w.buf.Len())
		w.buf.Write(data[:n])
		written += n
		w.size += int64(n)
		data = data[n:]
		if w.buf.Len() == partSize {
			if err := w.flush(); err != nil {
				return written, err
			}
		}
	}
	return written, nil
}

func (n *nodeService) pack(ctx context.Context, a nodeAccess, p packageRequest, emit func(nodeEvent) error) error {
	ctx, cancel := context.WithCancel(ctx)
	sink := &partWriter{ctx: ctx, client: n.client, urls: p.Parts, limit: p.Limit}
	defer func() { cancel(); _ = sink.wait() }()
	checksum := crc32.NewIEEE()
	archive := zip.NewWriter(io.MultiWriter(sink, checksum))
	sizes := make([]int64, 0, len(p.Assets))
	var event nodeEvent
	var last time.Time
	buf := make([]byte, 128<<10)
	for _, s := range p.Assets {
		before := event.Read
		res, err := n.source(ctx, a, s.URL)
		if err != nil {
			return err
		}
		err = func() error {
			defer res.Body.Close()
			dst, err := archive.CreateHeader(&zip.FileHeader{Name: s.Name, Method: zip.Store})
			if err != nil {
				return err
			}
			var size int64
			for {
				count, readErr := res.Body.Read(buf)
				size += int64(count)
				if size > sourceLimit {
					return errors.New("source exceeds limit")
				}
				if _, err := dst.Write(buf[:count]); err != nil {
					return err
				}
				event.Read += int64(count)
				event.Uploaded = int64(len(sink.tags)) * partSize
				if time.Since(last) >= 300*time.Millisecond {
					if err := emit(event); err != nil {
						return err
					}
					last = time.Now()
				}
				if readErr == io.EOF {
					break
				}
				if readErr != nil {
					return readErr
				}
			}
			if res.ContentLength >= 0 && size != res.ContentLength {
				return io.ErrUnexpectedEOF
			}
			return nil
		}()
		if err != nil {
			return err
		}
		sizes = append(sizes, event.Read-before)
		event.Count++
	}
	dst, err := archive.Create("prompts.md")
	if err != nil {
		return err
	}
	if _, err = io.WriteString(dst, p.Markdown); err != nil {
		return err
	}
	if err = archive.Close(); err != nil {
		return err
	}
	if err = sink.flush(); err != nil {
		return err
	}
	if err = sink.wait(); err != nil {
		return err
	}
	sum := checksum.Sum32()
	event.CRC32 = &sum
	event.Uploaded = sink.size
	event.Sizes = sizes
	event.ETags = sink.tags
	return emit(event)
}

func readPoolCA(path string) (*x509.CertPool, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(data) {
		return nil, errors.New("invalid pool CA")
	}
	return pool, nil
}
func runNode() error {
	ca, err := readPoolCA("/pool/ca.crt")
	if err != nil {
		return err
	}
	data, err := os.ReadFile("/pool/callers.json")
	if err != nil {
		return err
	}
	n := &nodeService{busy: make(chan struct{}, 1), client: privateHTTP()}
	speed, err := number("EXPORT_NODE_MIBPS", 32, 1, 1024)
	if err != nil {
		return err
	}
	n.bandwidth = rate.NewLimiter(rate.Limit(speed<<20), 256<<10)
	if err = json.Unmarshal(data, &n.access); err != nil {
		return err
	}
	srv := http.Server{Addr: net.JoinHostPort(env("EXPORT_BIND_IP", "127.0.0.1"), "9443"), Handler: n, ReadHeaderTimeout: 10 * time.Second, TLSConfig: &tls.Config{MinVersion: tls.VersionTLS13, ClientAuth: tls.RequireAndVerifyClientCert, ClientCAs: ca}}
	return srv.ListenAndServeTLS("/pool/tls.crt", "/pool/tls.key")
}
