package main

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/binary"
	"fmt"
	"hash/crc32"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"golang.org/x/sync/semaphore"
)

// 验证只有预算足够的成员使用内存，其他成员能够落盘。
func TestEntrySpillsWhenMemoryBudgetIsExhausted(t *testing.T) {
	payload := bytes.Repeat([]byte("a"), 128)
	client := &http.Client{Transport: roundTrip(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 200, ContentLength: int64(len(payload)), Body: io.NopCloser(bytes.NewReader(payload))}, nil
	})}
	store := storage{public: client}
	memory := semaphore.NewWeighted(int64(len(payload)))
	budget := &downloadBudget{limit: 1024}
	dir := t.TempDir()
	item := source{URL: "https://media.example/video", Name: "videos/01.mp4"}
	first := store.prepareEntry(context.Background(), item, 1024, dir, memory, budget)
	if first.err != nil || first.body.file != nil || first.body.data.Len() != len(payload) {
		t.Fatalf("expected first entry in memory: %v", first.err)
	}
	second := store.prepareEntry(context.Background(), item, 1024, dir, memory, budget)
	if second.err != nil || second.body.file == nil {
		t.Fatalf("expected second entry on disk: %v", second.err)
	}
	data, err := io.ReadAll(second.body.file)
	if err != nil || !bytes.Equal(data, payload) {
		t.Fatalf("unexpected temporary file contents: %v", err)
	}
	second.body.close()
	first.body.close()
	if !memory.TryAcquire(int64(len(payload))) {
		t.Fatal("memory reservation was not released")
	}
}

// 验证组内可上报进度，而且下一组要等待本组已发出的上传。
func TestVideoArchiveWaitsForFirstFiftyParts(t *testing.T) {
	payload := bytes.Repeat([]byte("a"), 100<<10)
	var mu sync.Mutex
	parts := make(map[int][]byte)
	firstRead := make(chan struct{}, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodGet:
			if strings.HasSuffix(r.URL.Path, "/1") {
				select {
				case <-firstRead:
				case <-time.After(5 * time.Second):
					t.Error("no progress reported while the first source was blocked")
				}
			}
			if strings.HasSuffix(r.URL.Path, "/51") {
				mu.Lock()
				if len(parts) != 50 {
					t.Errorf("next group started before 50 uploads: %d", len(parts))
				}
				mu.Unlock()
			}
			if strings.HasSuffix(r.URL.Path, "/51") {
				w.(http.Flusher).Flush()
			} else {
				w.Header().Set("Content-Length", strconv.Itoa(len(payload)))
			}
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
	store := storage{bucket: bucket, client: client, public: client, host: "media.example", internal: "internal.example", prefix: "media"}
	m := manifest{markdown: "# storyboard"}
	for i := 1; i <= 51; i++ {
		host, claimedSize := "media.example", int64(len(payload))
		if i%2 != 0 {
			host = "historical-tos.example"
		}
		if i == 51 {
			claimedSize = 0 // unknown declaration and chunked body both exercise disk staging.
		} else if i == 1 {
			claimedSize = 1234 // stale database size must not change the resulting ZIP.
		}
		m.sources = append(m.sources, source{URL: fmt.Sprintf("https://%s/media/%d", host, i), Name: fmt.Sprintf("videos/%02d.mp4", i), Bytes: claimedSize})
	}
	var counts []int
	progress := func(state archiveSnapshot) error {
		counts = append(counts, state.count)
		if state.count > 0 && state.count < 50 {
			select {
			case firstRead <- struct{}{}:
			default:
			}
		}
		return nil
	}
	_, size, err := store.buildArchive(context.Background(), "asset.zip", m, 16<<20, progress, func(source, int64) error { return nil }, nil)
	if err != nil {
		t.Fatal(err)
	}
	if len(parts) != 52 || !slices.IsSorted(counts) || len(counts) < 2 || counts[len(counts)-1] != 51 {
		t.Fatalf("unexpected parts/progress: %d %v", len(parts), counts)
	}
	var raw bytes.Buffer
	for i := 1; i <= 52; i++ {
		raw.Write(parts[i])
	}
	z, err := zip.NewReader(bytes.NewReader(raw.Bytes()), size)
	if err != nil {
		t.Fatal(err)
	}
	if len(z.File) != 52 || z.File[50].Name != "videos/51.mp4" || z.File[51].Name != "prompts.md" {
		t.Fatal("unexpected ZIP layout")
	}
	f, err := z.Open("videos/51.mp4")
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(f)
	f.Close()
	if err != nil || !bytes.Equal(got, payload) {
		t.Fatalf("bad video data: %v", err)
	}
}

// 验证 ZIP64 目录可以描述和读取超过传统 32 位大小限制的条目。
func TestZIP64ReadsEntryBeyondFourGiB(t *testing.T) {
	f, err := os.CreateTemp(t.TempDir(), "sparse-zip64")
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	offset := int64(1) << 32
	if _, err = f.Seek(offset, io.SeekStart); err != nil {
		t.Fatal(err)
	}
	payload := []byte("video beyond ZIP32 offset")
	entry := zipEntry{name: "人物.mp4", size: int64(len(payload)), compressed: int64(len(payload)), offset: offset, checksum: crc32.ChecksumIEEE(payload)}
	local := entry.localHeader()
	if _, err = f.Write(local); err != nil {
		t.Fatal(err)
	}
	if _, err = f.Write(payload); err != nil {
		t.Fatal(err)
	}
	central := entry.centralHeader()
	if _, err = f.Write(central); err != nil {
		t.Fatal(err)
	}
	dirOffset := uint64(offset) + uint64(len(local)+len(payload))
	footer := zip64End(1, uint64(len(central)), dirOffset)
	if binary.LittleEndian.Uint32(footer) != 0x06064b50 {
		t.Fatal("missing ZIP64 end record")
	}
	if _, err = f.Write(footer); err != nil {
		t.Fatal(err)
	}
	reader, err := zip.NewReader(f, int64(dirOffset)+int64(len(central)+len(footer)))
	if err != nil {
		t.Fatal(err)
	}
	body, err := reader.Open(entry.name)
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(body)
	body.Close()
	if err != nil || !bytes.Equal(got, payload) {
		t.Fatalf("ZIP64 content mismatch: %v", err)
	}
}
