package main

import (
	"archive/zip"
	"bytes"
	"context"
	"fmt"
	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
)

func TestRejoinZIPPieces(t *testing.T) {
	names := []string{"videos/01.mp4", "videos/02.mp4", "characters/人物.jpg", "prompts.md"}
	bodies := []string{"first-video", "second-video", "image", "# Export notes"}
	entries := make([]videoPart, len(names))
	var joined bytes.Buffer
	for i, name := range names {
		var one bytes.Buffer
		zipWriter := zip.NewWriter(&one)
		w, err := zipWriter.CreateHeader(&zip.FileHeader{Name: name, Method: zip.Store})
		if err != nil {
			t.Fatal(err)
		}
		if _, err = io.WriteString(w, bodies[i]); err != nil {
			t.Fatal(err)
		}
		if err = zipWriter.Close(); err != nil {
			t.Fatal(err)
		}
		fragment, err := splitEntry(one.Bytes())
		if err != nil {
			t.Fatal(err)
		}
		entries[i] = fragment
		joined.Write(fragment.body)
	}
	central, err := footer(entries, int64(joined.Len()))
	if err != nil {
		t.Fatal(err)
	}
	joined.Write(central)
	r, err := zip.NewReader(bytes.NewReader(joined.Bytes()), int64(joined.Len()))
	if err != nil {
		t.Fatal(err)
	}
	for i, file := range r.File {
		if file.Name != names[i] {
			t.Fatalf("bad member order: %s", file.Name)
		}
		entry, err := file.Open()
		if err != nil {
			t.Fatal(err)
		}
		data, err := io.ReadAll(entry)
		entry.Close()
		if err != nil || string(data) != bodies[i] {
			t.Fatalf("bad member: %s: %v", file.Name, err)
		}
	}
}

func TestVideoArchiveWaitsForFirstThirtyParts(t *testing.T) {
	payload := bytes.Repeat([]byte("a"), 100<<10)
	var mu sync.Mutex
	parts := make(map[int][]byte)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet:
			if strings.HasSuffix(r.URL.Path, "/31") {
				mu.Lock()
				if len(parts) != 30 {
					t.Errorf("next group started before 30 uploads: %d", len(parts))
				}
				mu.Unlock()
			}
			w.Header().Set("Content-Length", strconv.Itoa(len(payload)))
			_, _ = w.Write(payload)
		case r.URL.Query().Has("uploads"):
			fmt.Fprint(w, "<InitiateMultipartUploadResult><Bucket>exports</Bucket><Key>asset.zip</Key><UploadId>upload</UploadId></InitiateMultipartUploadResult>")
		case r.Method == http.MethodPut:
			number, _ := strconv.Atoi(r.URL.Query().Get("partNumber"))
			raw, err := io.ReadAll(r.Body)
			if err != nil {
				t.Error(err)
			}
			mu.Lock()
			parts[number] = raw
			mu.Unlock()
			w.Header().Set("ETag", fmt.Sprintf("\"part-%d\"", number))
		case r.Method == http.MethodPost:
			fmt.Fprint(w, "<CompleteMultipartUploadResult><Bucket>exports</Bucket><Key>asset.zip</Key><ETag>zip</ETag></CompleteMultipartUploadResult>")
		}
	}))
	defer server.Close()
	sdk, err := oss.New(server.URL, "local-id", "local-secret", oss.ForcePathStyle(true))
	if err != nil {
		t.Fatal(err)
	}
	bucket, err := sdk.Bucket("exports")
	if err != nil {
		t.Fatal(err)
	}
	client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		r.URL.Scheme = "http"
		r.URL.Host = strings.TrimPrefix(server.URL, "http://")
		return http.DefaultTransport.RoundTrip(r)
	})}
	store := storage{bucket: bucket, client: client, host: "media.example", internal: "internal.example", prefix: "media"}
	m := manifest{markdown: "# storyboard"}
	for i := 1; i <= 31; i++ {
		m.sources = append(m.sources, source{URL: fmt.Sprintf("https://media.example/media/%d", i), Name: fmt.Sprintf("videos/%02d.mp4", i), Bytes: int64(len(payload))})
	}
	var counts []int
	progress := func(count int, _, _ int64) error { counts = append(counts, count); return nil }
	_, size, err := store.buildArchive(context.Background(), "asset.zip", m, 16<<20, progress, func(source, int64) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	if len(parts) != 32 || fmt.Sprint(counts) != "[30 31 31]" {
		t.Fatalf("unexpected parts/progress: %d %v", len(parts), counts)
	}
	var raw bytes.Buffer
	for i := 1; i <= 32; i++ {
		raw.Write(parts[i])
	}
	z, err := zip.NewReader(bytes.NewReader(raw.Bytes()), size)
	if err != nil {
		t.Fatal(err)
	}
	if len(z.File) != 32 || z.File[30].Name != "videos/31.mp4" || z.File[31].Name != "prompts.md" {
		t.Fatal("unexpected ZIP layout")
	}
	f, err := z.Open("videos/31.mp4")
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(f)
	f.Close()
	if err != nil || !bytes.Equal(got, payload) {
		t.Fatalf("bad video data: %v", err)
	}
}
