package main

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"os"
	"strings"
	"sync"
	"time"
)

type Source struct {
	URL   string
	Bytes int64
	Name  string
}
type Spec struct {
	Index    int
	Sources  []Source
	Parts    []string
	Markdown string
}
type Config struct {
	PartSize int
	InFlight int
	Jobs     []Spec
	Limit    int64
	Plan     bool
}
type Part struct {
	ETag    string
	Size    int
	QoS     bool
	Failure string
}
type Result struct {
	Index    int
	Download int64
	GetQoS   int
	Parts    []*Part
	Failure  string
}

type byteCount int64

func (c *byteCount) Write(p []byte) (int, error) {
	*c += byteCount(len(p))
	return len(p), nil
}

func addMarkdown(writer *zip.Writer, markdown string) error {
	member, err := writer.Create("prompts.md")
	if err != nil {
		return err
	}
	_, err = io.WriteString(member, markdown)
	return err
}

// Empty STORE entries have the same ZIP32 overhead as their populated versions.
func plannedBytes(task Spec) int64 {
	if len(task.Sources)+1 >= math.MaxUint16 {
		return 0
	}
	var media int64
	for _, source := range task.Sources {
		if source.Bytes <= 0 || source.Bytes >= math.MaxUint32-media {
			return 0
		}
		media += source.Bytes
	}
	var overhead byteCount
	writer := zip.NewWriter(&overhead)
	for _, source := range task.Sources {
		if _, err := writer.CreateHeader(&zip.FileHeader{Name: source.Name, Method: zip.Store}); err != nil {
			return 0
		}
	}
	if addMarkdown(writer, task.Markdown) != nil || writer.Close() != nil {
		return 0
	}
	if total := media + int64(overhead); total < math.MaxUint32 {
		return total
	}
	return 0
}

var client = &http.Client{
	Transport: &http.Transport{MaxIdleConns: 256, MaxIdleConnsPerHost: 256, MaxConnsPerHost: 256,
		DialContext:         (&net.Dialer{Timeout: 8 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
		TLSHandshakeTimeout: 8 * time.Second, IdleConnTimeout: 60 * time.Second},
	Timeout:       180 * time.Second,
	CheckRedirect: func(req *http.Request, via []*http.Request) error { return http.ErrUseLastResponse },
}
var buffers sync.Pool
var progress = json.NewEncoder(os.Stdout)

func upload(ctx context.Context, url string, payload []byte) Part {
	req, err := http.NewRequestWithContext(ctx, http.MethodPut, url, bytes.NewReader(payload))
	if err != nil {
		return Part{Failure: "part request setup"}
	}
	response, err := client.Do(req)
	if err != nil {
		return Part{Failure: "part transport"}
	}
	defer response.Body.Close()
	io.Copy(io.Discard, io.LimitReader(response.Body, 8192))
	if response.StatusCode != 200 {
		return Part{Failure: fmt.Sprintf("part HTTP %d", response.StatusCode)}
	}
	etag := strings.Trim(response.Header.Get("ETag"), "\"")
	if etag == "" {
		return Part{Failure: "part ETag missing"}
	}
	return Part{ETag: etag, Size: len(payload), QoS: response.Header.Get("x-oss-qos-delay-time") != ""}
}

type Pending struct {
	ctx      context.Context
	cancel   context.CancelCauseFunc
	input    *json.Decoder
	urls     []string
	partSize int
	buf      []byte
	finished []*Part
	wg       sync.WaitGroup
	slots    chan struct{}
	limit    int64
	total    int64
}

func (s *Pending) submit() error {
	if len(s.buf) == 0 {
		return nil
	}
	if err := context.Cause(s.ctx); err != nil {
		return err
	}
	if len(s.urls) == 0 {
		first := len(s.finished) + 1
		var batch struct {
			First int
			Parts []string
		}
		if err := progress.Encode(map[string]int{"needPartsFrom": first}); err != nil {
			return fmt.Errorf("part request pipe")
		}
		if err := s.input.Decode(&batch); err != nil || batch.First != first || len(batch.Parts) == 0 || first+len(batch.Parts)-1 > 10000 {
			return fmt.Errorf("invalid signed part batch")
		}
		s.urls = batch.Parts
	}
	select {
	case s.slots <- struct{}{}:
	case <-s.ctx.Done():
		return context.Cause(s.ctx)
	}
	url, data := s.urls[0], s.buf
	s.urls = s.urls[1:]
	s.buf = nil
	// Keep this upload's result stable while the producer appends later parts.
	part := new(Part)
	s.finished = append(s.finished, part)
	s.wg.Add(1)
	go func() {
		defer s.wg.Done()
		defer func() { buffers.Put(data[:0]); <-s.slots }()
		*part = upload(s.ctx, url, data)
		if part.Failure != "" {
			s.cancel(fmt.Errorf("upload failed: %s", part.Failure))
		}
	}()
	return nil
}

func (s *Pending) Write(p []byte) (int, error) {
	length := len(p)
	if s.total+int64(length) > s.limit {
		return 0, fmt.Errorf("archive size limit")
	}
	s.total += int64(length)
	for len(p) > 0 {
		if s.buf == nil {
			if reuse := buffers.Get(); reuse != nil {
				s.buf = reuse.([]byte)
			}
			if s.buf == nil {
				s.buf = make([]byte, 0, s.partSize)
			}
		}
		amount := min(len(p), s.partSize-len(s.buf))
		s.buf = append(s.buf, p[:amount]...)
		p = p[amount:]
		if len(s.buf) == s.partSize {
			if err := s.submit(); err != nil {
				return length - len(p), err
			}
		}
	}
	return length, nil
}

func runJob(task Spec, config Config, input *json.Decoder) (result Result) {
	result.Index = task.Index
	ctx, cancel := context.WithCancelCause(context.Background())
	defer cancel(nil)
	sink := &Pending{ctx: ctx, cancel: cancel, input: input, urls: task.Parts, partSize: config.PartSize, slots: make(chan struct{}, config.InFlight), limit: config.Limit}
	defer func() {
		if result.Failure != "" && context.Cause(ctx) == nil {
			cancel(fmt.Errorf("%s", result.Failure))
		}
		sink.wg.Wait()
		if err := context.Cause(ctx); err != nil {
			result.Failure = err.Error()
		}
	}()
	writer := zip.NewWriter(sink)
	buffer := make([]byte, 1<<20)
	for i, source := range task.Sources {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, source.URL, nil)
		if err != nil {
			result.Failure = "source request setup"
			return
		}
		response, err := client.Do(req)
		if err != nil {
			result.Failure = "source transport"
			return
		}
		if response.StatusCode != 200 {
			response.Body.Close()
			result.Failure = fmt.Sprintf("source HTTP %d", response.StatusCode)
			return
		}
		if response.Header.Get("x-oss-qos-delay-time") != "" {
			result.GetQoS++
		}
		member, err := writer.CreateHeader(&zip.FileHeader{Name: source.Name, Method: zip.Store})
		if err != nil {
			response.Body.Close()
			result.Failure = "ZIP member setup"
			return
		}
		n, err := io.CopyBuffer(member, io.LimitReader(response.Body, 500*1024*1024+1), buffer)
		response.Body.Close()
		if err != nil || n > 500*1024*1024 || (response.ContentLength >= 0 && n != response.ContentLength) {
			result.Failure = "source length or ZIP write"
			return
		}
		result.Download += n
		if progress.Encode(map[string]int64{"processed": int64(i + 1), "bytes": result.Download}) != nil {
			result.Failure = "progress pipe"
			return
		}
	}
	if err := addMarkdown(writer, task.Markdown); err != nil {
		result.Failure = "Markdown write"
		return
	}
	if err := writer.Close(); err != nil {
		result.Failure = "ZIP finish"
		return
	}
	if err := sink.submit(); err != nil {
		result.Failure = "multipart finish"
		return
	}
	sink.wg.Wait()
	result.Parts = sink.finished
	for _, part := range result.Parts {
		if part.Failure != "" {
			result.Failure = part.Failure
			break
		}
	}
	return
}

func main() {
	var config Config
	input := json.NewDecoder(os.Stdin)
	if input.Decode(&config) != nil || len(config.Jobs) != 1 {
		os.Exit(2)
	}
	task := config.Jobs[0]
	if config.Plan {
		var initial struct {
			First int
			Parts []string
		}
		if progress.Encode(map[string]int64{"plannedBytes": plannedBytes(task)}) != nil ||
			input.Decode(&initial) != nil || initial.First != 1 || len(initial.Parts) == 0 || len(initial.Parts) > 10000 {
			os.Exit(2)
		}
		task.Parts = initial.Parts
	}
	result := runJob(task, config, input)
	progress.Encode(result)
}
