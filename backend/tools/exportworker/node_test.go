package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"hash/crc32"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

type nodeTransport func(*http.Request) (*http.Response, error)

func (f nodeTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestNodeManifestProgressAndArchive(t *testing.T) {
	var uploaded bytes.Buffer
	client := &http.Client{Transport: nodeTransport(func(r *http.Request) (*http.Response, error) {
		res := &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader("video")), ContentLength: 5}
		if r.Method == "PUT" {
			if _, err := io.Copy(&uploaded, r.Body); err != nil {
				t.Fatal(err)
			}
			res.Header.Set("ETag", "etag")
		}
		return res, nil
	})}
	a := nodeAccess{BucketHost: "bucket.oss-internal.example", Prefix: "mv/test/media"}
	n := nodeService{client: client, access: map[string]nodeAccess{"mv-test": a}, busy: make(chan struct{}, 1)}
	raw := "https://" + a.BucketHost + "/mv/test/media/"
	manifest := packageRequest{Assets: []source{{Name: "视频/01.mp4", URL: raw + "clip.mp4"}}, Markdown: "分镜", Parts: []string{raw + "archive.zip?partNumber=1"}, Limit: partSize}
	post := func(operation string) *httptest.ResponseRecorder {
		body, _ := json.Marshal(manifest)
		r := httptest.NewRequest("POST", operation, bytes.NewReader(body))
		r.TLS = &tls.ConnectionState{VerifiedChains: [][]*x509.Certificate{{{Subject: pkix.Name{CommonName: "mv-test"}}}}}
		w := httptest.NewRecorder()
		n.ServeHTTP(w, r)
		return w
	}
	w := post("/package")
	if w.Code != 200 {
		t.Fatalf("package status %d", w.Code)
	}
	var event nodeEvent
	dec := json.NewDecoder(w.Body)
	for dec.More() {
		if err := dec.Decode(&event); err != nil {
			t.Fatal(err)
		}
	}
	if event.CRC32 == nil || *event.CRC32 != crc32.ChecksumIEEE(uploaded.Bytes()) {
		t.Fatal("node receipt checksum mismatch")
	}
	if event.Count != 1 || event.Read != 5 || event.Uploaded != int64(uploaded.Len()) || len(event.ETags) != 1 {
		t.Fatalf("bad completion: %+v", event)
	}
	z, err := zip.NewReader(bytes.NewReader(uploaded.Bytes()), int64(uploaded.Len()))
	if err != nil {
		t.Fatal(err)
	}
	if len(z.File) != 2 || z.File[0].Name != "视频/01.mp4" || z.File[1].Name != "prompts.md" {
		t.Fatal("unexpected members")
	}
	for i, expected := range []string{"video", "分镜"} {
		f, err := z.File[i].Open()
		if err != nil {
			t.Fatal(err)
		}
		data, err := io.ReadAll(f)
		f.Close()
		if err != nil || string(data) != expected {
			t.Fatal("bad ZIP content")
		}
	}
	if download := post("/fetch"); download.Code != 200 || download.Body.String() != "video" {
		t.Fatal("fetch failed")
	}
	n.busy <- struct{}{}
	if post("/package").Code != 429 || post("/fetch").Code != 429 {
		t.Fatal("one slot shared between operations")
	}
	<-n.busy
	manifest.Parts[0] = strings.Replace(manifest.Parts[0], "/test/", "/production/", 1)
	if post("/package").Code != 400 {
		t.Fatal("wrong environment accepted")
	}
}

func TestDispatchSkipsOccupiedNode(t *testing.T) {
	var calls []string
	p := nodePool{endpoints: []string{"https://first", "https://second"}, client: &http.Client{Transport: nodeTransport(func(r *http.Request) (*http.Response, error) {
		calls = append(calls, r.URL.Host)
		status := 200
		if r.URL.Host == "first" {
			status = 429
		}
		return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(""))}, nil
	})}}
	res, err := p.request(context.Background(), "/fetch", packageRequest{})
	if err != nil {
		t.Fatal(err)
	}
	res.Body.Close()
	if strings.Join(calls, ",") != "first,second" {
		t.Fatal(calls)
	}
}
