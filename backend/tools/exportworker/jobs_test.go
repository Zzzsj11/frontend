package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"sync"
	"testing"
	"time"
)

func TestInterruptedChildTransferUsesOneJobAndOneByteBudget(t *testing.T) {
	content := []byte("child ZIP contents")
	var mu sync.Mutex
	var names []string
	runner := &jobRunner{namespace: "mv-export-test", pending: map[string]chan jobPeer{}}
	var wg sync.WaitGroup
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "GET" {
			fmt.Fprint(w, `{"status":{}}`)
			return
		}
		var obj struct{ Metadata struct{ Name string } }
		if err := json.NewDecoder(r.Body).Decode(&obj); err != nil {
			t.Error(err)
			return
		}
		name := obj.Metadata.Name
		mu.Lock()
		names = append(names, name)
		mu.Unlock()
		w.WriteHeader(201)
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 2; i++ {
				left, right := net.Pipe()
				c := socket(right)
				runner.mu.Lock()
				p := runner.pending[name]
				runner.mu.Unlock()
				select {
				case p <- jobPeer{socket(left), jobHello{name, fmt.Sprint(i), "test-node"}}:
				case <-time.After(3 * time.Second):
					t.Error("receiver unavailable")
					left.Close()
					right.Close()
					return
				}
				var work jobWork
				if err := c.receive(&work, 8192); err != nil {
					t.Error(err)
					right.Close()
					return
				}
				_ = c.message(zipHeader{int64(len(content))})
				if i == 0 && work.Manifest.Assets[0].Name == "broken.zip" {
					right.Write(content[:4])
					right.Close()
					continue
				}
				right.Write(content)
				var ack jobAck
				if err := c.receive(&ack, 1024); err != nil || !ack.Accepted {
					t.Errorf("missing receipt: %v", err)
				}
				right.Close()
				return
			}
		}()
	}))
	defer server.Close()
	runner.api = server.Client()
	runner.cfg = jobConfig{APIs: []string{server.URL}, Slots: 2}
	s := storage{jobs: runner, bundleIO: &bundleIO{}}
	budget := &downloadBudget{limit: int64(2 * len(content))}
	dir := t.TempDir()
	for _, name := range []string{"completed.zip", "broken.zip"} {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		item := source{Name: name, URL: "https://example.org/" + name, Bytes: int64(len(content))}
		files, err := s.bundleIO.tryReserve(dir, []source{item})
		if err != nil {
			t.Fatal(err)
		}
		result := s.prepareJobEntry(ctx, item, 1024, files[0], budget)
		cancel()
		if result.err != nil {
			t.Fatal(result.err)
		}
		got, err := io.ReadAll(result.body.file)
		result.body.close()
		files.close()
		if err != nil || !bytes.Equal(content, got) {
			t.Fatal("incorrect child ZIP")
		}
	}
	wg.Wait()
	if len(names) != 2 || names[0] == names[1] || budget.received.Load() != budget.limit {
		t.Fatal("incorrect submission or byte count")
	}
	files, _ := os.ReadDir(dir)
	if len(files) != 0 {
		t.Fatal("partial ZIP retained")
	}
}
