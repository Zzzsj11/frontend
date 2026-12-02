package main

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path"
	"strings"
	"sync"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

const partSize = 16 << 20
const sourceLimit = 500 << 20

type storage struct {
	bucket                 *oss.Bucket
	client, public         *http.Client
	host, internal, prefix string
}

func newStorage(c config) (storage, error) {
	suffix := ".oss-" + c.region
	host := c.bucket + suffix + ".aliyuncs.com"
	internal := c.bucket + suffix + "-internal.aliyuncs.com"
	sdk, err := oss.New("https://oss-"+c.region+"-internal.aliyuncs.com", os.Getenv("OSS_ACCESS_KEY_ID"), os.Getenv("OSS_ACCESS_KEY_SECRET"),
		oss.AuthVersion(oss.AuthV4), oss.Region(c.region), oss.Timeout(8, 180))
	if err != nil {
		return storage{}, err
	}
	bucket, err := sdk.Bucket(c.bucket)
	if err != nil {
		return storage{}, err
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.Proxy = nil
	transport.MaxIdleConnsPerHost = 32
	rejectRedirect := func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	restricted := transport.Clone()
	restricted.DialContext = publicDial
	return storage{bucket: bucket, client: &http.Client{Transport: transport, Timeout: 180 * time.Second, CheckRedirect: rejectRedirect},
		public: &http.Client{Transport: restricted, Timeout: 180 * time.Second, CheckRedirect: rejectRedirect}, host: host, internal: internal, prefix: c.prefix}, nil
}

var providerProxyRange = netip.MustParsePrefix("198.18.0.0/15")

var reserved = []netip.Prefix{
	netip.MustParsePrefix("100.64.0.0/10"), netip.MustParsePrefix("192.0.0.0/24"), providerProxyRange,
	netip.MustParsePrefix("240.0.0.0/4"), netip.MustParsePrefix("64:ff9b::/96"), netip.MustParsePrefix("64:ff9b:1::/48"),
	netip.MustParsePrefix("2002::/16"), netip.MustParsePrefix("2001::/32"),
}

func publicDial(ctx context.Context, network, addr string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, err
	}
	ips, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil {
		return nil, err
	}
	dialer := net.Dialer{Timeout: 8 * time.Second}
	var checked []netip.Addr
	for _, address := range ips {
		ip := address.Unmap()
		if host == "files.toapis.cn" && port == "443" && providerProxyRange.Contains(ip) {
			checked = append(checked, ip)
			continue
		}
		if !ip.IsGlobalUnicast() || ip.IsPrivate() {
			return nil, errors.New("media host resolved to a private address")
		}
		for _, subnet := range reserved {
			if subnet.Contains(ip) {
				return nil, errors.New("media host resolved to a reserved address")
			}
		}
		checked = append(checked, ip)
	}
	for _, ip := range checked {
		conn, err := dialer.DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
		if err == nil {
			return conn, nil
		}
	}
	return nil, errors.New("media host has no reachable public address")
}

func (s storage) get(ctx context.Context, raw string) (*http.Response, error) {
	for range 4 {
		response, err := s.getOnce(ctx, raw)
		if err != nil {
			return nil, err
		}
		if response.StatusCode == http.StatusOK {
			return response, nil
		}
		response.Body.Close()
		if response.StatusCode < 300 || response.StatusCode >= 400 || response.Header.Get("Location") == "" {
			return nil, fmt.Errorf("media GET returned HTTP %d", response.StatusCode)
		}
		original, _ := url.Parse(raw)
		target, err := original.Parse(response.Header.Get("Location"))
		if err != nil {
			return nil, errors.New("invalid media redirect")
		}
		raw = target.String()
	}
	return nil, errors.New("too many media redirects")
}

func (s storage) getOnce(ctx context.Context, raw string) (*http.Response, error) {
	u, err := url.Parse(raw)
	if err != nil || u.User != nil || u.Hostname() == "" {
		return nil, errors.New("invalid media URL")
	}
	https := u.Scheme == "https" && (u.Port() == "" || u.Port() == "443")
	legacyHTTP := u.Scheme == "http" && u.Hostname() == "store.vod-qcloud.com" && (u.Port() == "" || u.Port() == "80")
	if !https && !legacyHTTP {
		return nil, errors.New("invalid media URL scheme or port")
	}
	client := s.public
	if strings.EqualFold(u.Hostname(), s.host) {
		clean := strings.TrimPrefix(u.Path, "/")
		if u.Host != s.host || !strings.HasPrefix(clean, s.prefix+"/") || path.Clean(clean) != clean || strings.ContainsAny(clean, "%\\") || u.RawQuery != "" || u.Fragment != "" {
			return nil, errors.New("invalid OSS object path")
		}
		u.Host = s.internal
		client = s.client
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, errors.New("invalid media request")
	}
	req.Header.Set("Accept-Encoding", "identity")
	response, err := client.Do(req)
	if err != nil {
		return nil, errors.New("media GET failed")
	}
	return response, nil
}

type multipart struct {
	ctx          context.Context
	cancel       context.CancelCauseFunc
	bucket       *oss.Bucket
	upload       oss.InitiateMultipartUploadResult
	pending      []byte
	parts        []*oss.UploadPart
	slots        chan struct{}
	buffers      chan []byte
	wg           sync.WaitGroup
	total, limit int64
}

func (m *multipart) submit() error {
	if len(m.pending) == 0 {
		return nil
	}
	if len(m.parts) >= 10000 {
		return errors.New("too many OSS parts")
	}
	select {
	case m.slots <- struct{}{}:
	case <-m.ctx.Done():
		return context.Cause(m.ctx)
	}
	body := m.pending
	m.pending = nil
	number := len(m.parts) + 1
	part := new(oss.UploadPart)
	m.parts = append(m.parts, part)
	m.wg.Add(1)
	go func() {
		defer m.wg.Done()
		defer func() { m.buffers <- body[:0]; <-m.slots }()
		uploaded, err := m.bucket.UploadPart(m.upload, bytes.NewReader(body), int64(len(body)), number, oss.WithContext(m.ctx))
		if err != nil {
			m.cancel(fmt.Errorf("OSS part %d failed", number))
			return
		}
		if uploaded.ETag == "" {
			m.cancel(errors.New("OSS part missing ETag"))
			return
		}
		*part = uploaded
	}()
	return nil
}

func (m *multipart) Write(data []byte) (int, error) {
	if m.total+int64(len(data)) > m.limit {
		return 0, errors.New("archive exceeds size limit")
	}
	written := 0
	for len(data) > 0 {
		if err := context.Cause(m.ctx); err != nil {
			return written, err
		}
		if m.pending == nil {
			select {
			case m.pending = <-m.buffers:
			default:
				m.pending = make([]byte, 0, partSize)
			}
		}
		n := min(len(data), partSize-len(m.pending))
		m.pending = append(m.pending, data[:n]...)
		data = data[n:]
		written += n
		m.total += int64(n)
		if len(m.pending) == partSize {
			if err := m.submit(); err != nil {
				return written, err
			}
		}
	}
	return written, nil
}

type archiveProgress func(count int, bytes, size int64) error
type sourceSize func(source, int64) error

func (s storage) archive(ctx context.Context, key string, m manifest, limit int64, progress archiveProgress, saveSize sourceSize) (string, int64, error) {
	upload, err := s.bucket.InitiateMultipartUpload(key, oss.ContentType("application/zip"), oss.WithContext(ctx))
	if err != nil {
		return "", 0, errors.New("OSS multipart initialization failed")
	}
	uploadCtx, cancel := context.WithCancelCause(ctx)
	sink := &multipart{ctx: uploadCtx, cancel: cancel, bucket: s.bucket, upload: upload, limit: limit, slots: make(chan struct{}, 2), buffers: make(chan []byte, 3)}
	done := false
	defer func() {
		cancel(nil)
		sink.wg.Wait()
		if !done {
			cleanup, stop := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer stop()
			_ = s.bucket.AbortMultipartUpload(upload, oss.WithContext(cleanup))
		}
	}()
	archive := zip.NewWriter(sink)
	buf := make([]byte, 1<<20)
	var total int64
	entryLimit := int64(sourceLimit)
	if m.bundle {
		entryLimit = limit
	}
	for i, item := range m.sources {
		if !safeMember(item.Name) {
			return "", 0, errors.New("invalid ZIP member name")
		}
		n, err := s.writeSource(uploadCtx, archive, item, entryLimit, buf)
		if err != nil {
			return "", 0, err
		}
		total += n
		if item.Scope == "private" && item.Bytes == 0 {
			if err = saveSize(item, n); err != nil {
				return "", 0, err
			}
		}
		if err = progress(i+1, total, 0); err != nil {
			return "", 0, err
		}
	}
	if !m.bundle {
		file, err := archive.Create("prompts.md")
		if err != nil {
			return "", 0, err
		}
		if _, err = io.WriteString(file, m.markdown); err != nil {
			return "", 0, err
		}
	}
	if err = archive.Close(); err != nil {
		return "", 0, err
	}
	if err = sink.submit(); err != nil {
		return "", 0, err
	}
	sink.wg.Wait()
	if err = context.Cause(uploadCtx); err != nil {
		return "", 0, err
	}
	if err = progress(len(m.sources), total, sink.total); err != nil {
		return "", 0, err
	}
	parts := make([]oss.UploadPart, len(sink.parts))
	for i, p := range sink.parts {
		parts[i] = *p
	}
	if _, err = s.bucket.CompleteMultipartUpload(upload, parts, oss.WithContext(uploadCtx)); err != nil {
		return "", 0, errors.New("OSS multipart completion failed")
	}
	done = true
	address := url.URL{Scheme: "https", Host: s.host, Path: "/" + key}
	return address.String(), sink.total, nil
}

func safeMember(name string) bool {
	return name != "" && name != "." && name != ".." && name == path.Clean(name) && !strings.HasPrefix(name, "/") &&
		!strings.HasPrefix(name, "../") && !strings.ContainsAny(name, "\\:\x00")
}

func (s storage) writeSource(ctx context.Context, archive *zip.Writer, item source, limit int64, buf []byte) (int64, error) {
	response, err := s.get(ctx, item.URL)
	if err != nil {
		return 0, err
	}
	defer response.Body.Close()
	if response.ContentLength > limit {
		return 0, errors.New("media exceeds size limit")
	}
	file, err := archive.CreateHeader(&zip.FileHeader{Name: item.Name, Method: zip.Store})
	if err != nil {
		return 0, err
	}
	n, err := io.CopyBuffer(file, io.LimitReader(response.Body, limit+1), buf)
	if err != nil {
		return 0, err
	}
	if n > limit || (response.ContentLength >= 0 && n != response.ContentLength) {
		return 0, errors.New("invalid media length")
	}
	return n, nil
}
