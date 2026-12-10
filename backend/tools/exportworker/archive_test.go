package main

import (
	"archive/zip"
	"bytes"
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
)

// 用本地 HTTP 服务验证上传行为，并重组分片检验最终 ZIP。
func TestArchiveMultipart(t *testing.T) {
	payload := bytes.Repeat([]byte("video"), (partSize+200)/5)
	var mu sync.Mutex
	uploaded := map[int][]byte{}
	var completed, aborted bool
	reads := 0
	partialRead := make(chan struct{}, 1)
	firstPartConfirmed := make(chan struct{}, 1)
	waitForProgress := func(event <-chan struct{}, stage string) {
		select {
		case <-event:
		case <-time.After(5 * time.Second):
			t.Errorf("no progress reported during %s", stage)
		}
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Method != "GET" && !strings.HasPrefix(r.Header.Get("Authorization"), "OSS4-HMAC-SHA256 ") {
			t.Error("missing OSS V4 authorization")
		}
		switch {
		case r.Method == "GET":
			w.Header().Set("Content-Length", strconv.Itoa(len(payload)))
			reads++
			if reads == 1 {
				half := len(payload) / 2
				_, _ = w.Write(payload[:half])
				w.(http.Flusher).Flush()
				waitForProgress(partialRead, "a partially read video")
				_, _ = w.Write(payload[half:])
			}
		case r.URL.Query().Has("uploads"):
			fmt.Fprint(w, "<InitiateMultipartUploadResult><Bucket>exports</Bucket><Key>asset.zip</Key><UploadId>upload</UploadId></InitiateMultipartUploadResult>")
		case r.Method == "PUT":
			part, _ := strconv.Atoi(r.URL.Query().Get("partNumber"))
			if part == 2 {
				// Let the first part finish while this part waits.
				mu.Unlock()
				waitForProgress(firstPartConfirmed, "a partially uploaded ZIP")
				mu.Lock()
			}
			uploaded[part], _ = io.ReadAll(r.Body)
			w.Header().Set("ETag", fmt.Sprintf("\"part-%d\"", part))
		case r.Method == "POST":
			completed = true
			fmt.Fprint(w, "<CompleteMultipartUploadResult><Bucket>exports</Bucket><Key>asset.zip</Key><ETag>zip</ETag></CompleteMultipartUploadResult>")
		case r.Method == "DELETE":
			aborted = true
			w.WriteHeader(http.StatusNoContent)
		}
	}))
	defer server.Close()
	sdk, err := oss.New(server.URL, "local-id", "local-secret", oss.ForcePathStyle(true), oss.AuthVersion(oss.AuthV4), oss.Region("cn-shenzhen"))
	if err != nil {
		t.Fatal(err)
	}
	bucket, err := sdk.Bucket("exports")
	if err != nil {
		t.Fatal(err)
	}
	// Route the validated HTTPS source to the local test server.
	store := storage{bucket: bucket, public: &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		r.URL.Scheme = "http"
		r.URL.Host = strings.TrimPrefix(server.URL, "http://")
		return http.DefaultTransport.RoundTrip(r)
	})}, host: "output.example"}
	data := manifest{sources: []source{{URL: "https://source.example/video", Name: "videos/01.mp4"}}, markdown: "# storyboard"}
	progress := func(state archiveSnapshot) error {
		switch {
		case state.count == 0 && state.read > 0:
			if percent, _ := state.display(1); state.expected != int64(len(payload)) || percent <= 5 || percent >= 65 {
				t.Errorf("invalid partial read progress: %+v, percent %d", state, percent)
			}
			select {
			case partialRead <- struct{}{}:
			default:
			}
		case state.uploaded > 0 && state.archiveSize == 0:
			if percent, _ := state.display(1); percent <= 65 || percent >= 95 {
				t.Errorf("invalid partial upload progress: %+v, percent %d", state, percent)
			}
			select {
			case firstPartConfirmed <- struct{}{}:
			default:
			}
		}
		return nil
	}
	save := func(source, int64) error { return nil }
	_, size, err := store.buildArchive(context.Background(), "asset.zip", data, 2*partSize, progress, save, nil)
	if err != nil {
		t.Fatal(err)
	}
	if !completed || aborted || len(uploaded) != 2 || len(uploaded[1]) != len(payload)+50+len("videos/01.mp4") {
		t.Fatalf("unexpected multipart state (%t, %t, %d)", completed, aborted, len(uploaded))
	}
	zipData := append(uploaded[1], uploaded[2]...)
	reader, err := zip.NewReader(bytes.NewReader(zipData), size)
	if err != nil {
		t.Fatal(err)
	}
	if len(reader.File) != 2 || reader.File[0].Name != "videos/01.mp4" || reader.File[1].Name != "prompts.md" {
		t.Fatalf("unexpected ZIP member order: %v", reader.File)
	}
	for name, want := range map[string][]byte{"videos/01.mp4": payload, "prompts.md": []byte(data.markdown)} {
		file, err := reader.Open(name)
		if err != nil {
			t.Fatal(err)
		}
		got, err := io.ReadAll(file)
		_ = file.Close()
		if err != nil || !bytes.Equal(got, want) {
			t.Fatalf("incorrect member %s: %v", name, err)
		}
	}
	if _, _, err = store.buildArchive(context.Background(), "asset.zip", data, 500, progress, save, nil); err == nil || !aborted {
		t.Fatalf("limited archive should abort: %v", err)
	}
}

type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
