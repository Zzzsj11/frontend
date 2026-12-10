package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

type nodePool struct {
	endpoints []string
	next      atomic.Uint64
	client    *http.Client
}

func loadNodePool() (*nodePool, error) {
	raw := strings.TrimSpace(os.Getenv("EXPORT_NODE_ENDPOINTS"))
	dir := env("EXPORT_NODE_TLS_DIR", "/run/export-pool")
	if raw == "" {
		data, err := os.ReadFile(dir + "/endpoints")
		if errors.Is(err, os.ErrNotExist) {
			return nil, nil
		}
		if err != nil {
			return nil, err
		}
		raw = strings.TrimSpace(string(data))
		if raw == "" {
			return nil, errors.New("empty export node configuration")
		}
	}
	ca, err := readPoolCA(dir + "/ca.crt")
	if err != nil {
		return nil, err
	}
	cert, err := tls.LoadX509KeyPair(dir+"/tls.crt", dir+"/tls.key")
	if err != nil {
		return nil, err
	}
	client := privateHTTP()
	client.Transport.(*http.Transport).TLSClientConfig = &tls.Config{MinVersion: tls.VersionTLS13, RootCAs: ca, ServerName: "mv-export-node", Certificates: []tls.Certificate{cert}}
	p := &nodePool{client: client}
	seen := map[string]bool{}
	for _, v := range strings.Split(raw, ",") {
		v = strings.TrimSpace(v)
		u, err := url.Parse(v)
		if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil || u.RequestURI() != "/" || seen[u.Host] {
			return nil, errors.New("invalid export node endpoint")
		}
		seen[u.Host] = true
		p.endpoints = append(p.endpoints, "https://"+u.Host)
	}
	if len(p.endpoints) > 4 {
		return nil, errors.New("maximum four export nodes")
	}
	return p, nil
}

func (p *nodePool) request(ctx context.Context, operation string, m packageRequest) (*http.Response, error) {
	data, err := json.Marshal(m)
	if err != nil {
		return nil, err
	}
	if len(data) > 16<<20 {
		return nil, errors.New("export manifest too large")
	}
	start := int((p.next.Add(1) - 1) % uint64(len(p.endpoints)))
	deadline := time.Now().Add(3 * time.Minute)
	for {
		live := false
		for i := range p.endpoints {
			endpoint := p.endpoints[(start+i)%len(p.endpoints)]
			req, err := http.NewRequestWithContext(ctx, "POST", endpoint+operation, bytes.NewReader(data))
			if err != nil {
				return nil, err
			}
			resp, err := p.client.Do(req)
			if err != nil {
				if ctx.Err() != nil {
					return nil, ctx.Err()
				}
				continue
			}
			if resp.StatusCode == 200 {
				log.Printf("export pool %s on %s", operation, endpoint)
				return resp, nil
			}
			resp.Body.Close()
			if resp.StatusCode != 429 {
				return nil, fmt.Errorf("export node returned %d", resp.StatusCode)
			}
			live = true
		}
		if !live && time.Now().After(deadline) {
			return nil, errors.New("export nodes unavailable")
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(time.Second):
		}
	}
}

func (s storage) poolSource(item source) (source, error) {
	u, err := url.Parse(item.URL)
	if err != nil {
		return item, errors.New("invalid asset URL")
	}
	if u.Host != s.host {
		return item, nil
	}
	key := strings.TrimPrefix(u.Path, "/")
	if !safeMember(key) || !strings.HasPrefix(key, s.prefix+"/") || u.RawQuery != "" || u.Fragment != "" {
		return item, errors.New("invalid asset key")
	}
	item.URL, err = s.bucket.SignURL(key, oss.HTTPGet, 21600)
	return item, err
}

func (s storage) pooledArchive(ctx context.Context, key string, m manifest, limit int64, progress archiveProgress, saveSize sourceSize) (string, int64, error) {
	if s.jobs == nil {
		return s.packageAttempt(ctx, key, m, limit, progress, saveSize, nil)
	}
	var address string
	var size int64
	err := s.jobs.execute(ctx, "package", func(ctx context.Context, c *jobConn) error {
		var err error
		address, size, err = s.packageAttempt(ctx, key, m, limit, progress, saveSize, c)
		var stream *jobStreamError
		if errors.As(err, &stream) {
			return err
		}
		return localJobError(err)
	})
	return address, size, err
}

type jobStreamError struct{ error }

func (s storage) packageAttempt(ctx context.Context, key string, m manifest, limit int64, progress archiveProgress, saveSize sourceSize, c *jobConn) (string, int64, error) {
	request := packageRequest{Limit: limit, Markdown: m.markdown}
	var expected int64
	unknown := false
	for _, item := range m.sources {
		signed, err := s.poolSource(item)
		if err != nil {
			return "", 0, err
		}
		request.Assets = append(request.Assets, signed)
		expected += item.Bytes
		unknown = unknown || item.Bytes <= 0
	}
	upload, err := s.bucket.InitiateMultipartUpload(key, oss.ContentType("application/zip"), oss.WithContext(ctx))
	if err != nil {
		return "", 0, err
	}
	done := false
	defer func() {
		if !done {
			cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer cancel()
			if err := s.bucket.AbortMultipartUpload(upload, oss.WithContext(cleanup)); err != nil {
				log.Print("export pool multipart cleanup failed")
			}
		}
	}()
	for i := 1; int64(i-1)*partSize < limit; i++ {
		address, err := s.bucket.SignURL(key, oss.HTTPPut, 21600, oss.AddParam("uploadId", upload.UploadID), oss.AddParam("partNumber", fmt.Sprint(i)))
		if err != nil {
			return "", 0, err
		}
		request.Parts = append(request.Parts, address)
	}
	var next func(*nodeEvent) error
	if c != nil {
		if err = writeJobRequest(c, "package", request); err != nil {
			return "", 0, &jobStreamError{err}
		}
		next = func(e *nodeEvent) error { return c.receive(e, 4<<20) }
	} else {
		res, err := s.pool.request(ctx, "/package", request)
		if err != nil {
			return "", 0, err
		}
		defer res.Body.Close()
		decoder := json.NewDecoder(res.Body)
		next = func(e *nodeEvent) error { return decoder.Decode(e) }
	}
	for {
		var e nodeEvent
		if err := next(&e); err != nil {
			return "", 0, &jobStreamError{err}
		}
		if e.Error != "" {
			return "", 0, errors.New("node failed to transfer package")
		}
		snapshot := archiveSnapshot{count: e.Count, read: e.Read, uploaded: e.Uploaded, expected: expected, hasUnknownSize: unknown}
		if len(e.ETags) > 0 {
			snapshot.archiveSize = e.Uploaded
		}
		if err := progress(snapshot); err != nil {
			return "", 0, err
		}
		if len(e.ETags) == 0 {
			continue
		}
		if e.Count != len(m.sources) || e.Uploaded <= 0 || e.Uploaded > limit || int64(len(e.ETags)) != (e.Uploaded+partSize-1)/partSize {
			return "", 0, errors.New("invalid node receipt")
		}
		if len(e.Sizes) != len(m.sources) {
			return "", 0, errors.New("invalid node asset sizes")
		}
		for i, item := range m.sources {
			if item.Scope == "private" && item.Bytes == 0 {
				if err := saveSize(item, e.Sizes[i]); err != nil {
					return "", 0, err
				}
			}
		}
		parts := make([]oss.UploadPart, len(e.ETags))
		for i, tag := range e.ETags {
			parts[i] = oss.UploadPart{PartNumber: i + 1, ETag: tag}
		}
		completed, err := s.bucket.CompleteMultipartUpload(upload, parts, oss.WithContext(ctx))
		if err != nil {
			return "", 0, err
		}
		done = true
		if m.receipt != nil && e.CRC32 != nil {
			*m.receipt = archiveIdentity{CRC32: *e.CRC32, ETag: completed.ETag}
		}
		address := url.URL{Scheme: "https", Host: s.host, Path: "/" + key}
		return address.String(), e.Uploaded, nil
	}
}

func (s storage) fetchArchive(ctx context.Context, item source, limit int64) (*http.Response, error) {
	item, err := s.poolSource(item)
	if err != nil {
		return nil, err
	}
	return s.pool.request(ctx, "/fetch", packageRequest{Limit: limit, Assets: []source{item}})
}
