package main

import (
	"archive/zip"
	"bytes"
	"compress/flate"
	"context"
	"encoding/binary"
	"errors"
	"hash/crc32"
	"io"
	"log"
	"math"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"golang.org/x/sync/semaphore"
)

const sourcesPerGroup = 50
const entryMemoryLimit = 3 << 30
const directPartLimit = 64 << 20

type zipEntry struct {
	name                     string
	method                   uint16
	checksum                 uint32
	size, compressed, offset int64
}

func (e zipEntry) localHeader() []byte {
	b := make([]byte, 30, 30+len(e.name)+20)
	binary.LittleEndian.PutUint32(b[0:], 0x04034b50)
	binary.LittleEndian.PutUint16(b[4:], 45)
	binary.LittleEndian.PutUint16(b[6:], 0x800)
	binary.LittleEndian.PutUint16(b[8:], e.method)
	binary.LittleEndian.PutUint16(b[12:], 33)
	binary.LittleEndian.PutUint32(b[14:], e.checksum)
	binary.LittleEndian.PutUint32(b[18:], math.MaxUint32)
	binary.LittleEndian.PutUint32(b[22:], math.MaxUint32)
	binary.LittleEndian.PutUint16(b[26:], uint16(len(e.name)))
	binary.LittleEndian.PutUint16(b[28:], 20)
	return e.appendExtra(append(b, e.name...), false)
}

func (e zipEntry) centralHeader() []byte {
	b := make([]byte, 46, 46+len(e.name)+28)
	binary.LittleEndian.PutUint32(b[0:], 0x02014b50)
	binary.LittleEndian.PutUint16(b[4:], 45)
	binary.LittleEndian.PutUint16(b[6:], 45)
	binary.LittleEndian.PutUint16(b[8:], 0x800)
	binary.LittleEndian.PutUint16(b[10:], e.method)
	binary.LittleEndian.PutUint16(b[14:], 33)
	binary.LittleEndian.PutUint32(b[16:], e.checksum)
	binary.LittleEndian.PutUint32(b[20:], math.MaxUint32)
	binary.LittleEndian.PutUint32(b[24:], math.MaxUint32)
	binary.LittleEndian.PutUint16(b[28:], uint16(len(e.name)))
	binary.LittleEndian.PutUint16(b[30:], 28)
	binary.LittleEndian.PutUint32(b[42:], math.MaxUint32)
	return e.appendExtra(append(b, e.name...), true)
}

func (e zipEntry) appendExtra(b []byte, central bool) []byte {
	b = binary.LittleEndian.AppendUint16(b, 1)
	length := uint16(16)
	if central {
		length = 24
	}
	b = binary.LittleEndian.AppendUint16(b, length)
	b = binary.LittleEndian.AppendUint64(b, uint64(e.size))
	b = binary.LittleEndian.AppendUint64(b, uint64(e.compressed))
	if central {
		b = binary.LittleEndian.AppendUint64(b, uint64(e.offset))
	}
	return b
}

func zip64End(entries, length, offset uint64) []byte {
	b := make([]byte, 98)
	binary.LittleEndian.PutUint32(b[0:], 0x06064b50)
	binary.LittleEndian.PutUint64(b[4:], 44)
	binary.LittleEndian.PutUint16(b[12:], 45)
	binary.LittleEndian.PutUint16(b[14:], 45)
	binary.LittleEndian.PutUint64(b[24:], entries)
	binary.LittleEndian.PutUint64(b[32:], entries)
	binary.LittleEndian.PutUint64(b[40:], length)
	binary.LittleEndian.PutUint64(b[48:], offset)
	binary.LittleEndian.PutUint32(b[56:], 0x07064b50)
	binary.LittleEndian.PutUint64(b[64:], offset+length)
	binary.LittleEndian.PutUint32(b[72:], 1)
	binary.LittleEndian.PutUint32(b[76:], 0x06054b50)
	binary.LittleEndian.PutUint16(b[84:], math.MaxUint16)
	binary.LittleEndian.PutUint16(b[86:], math.MaxUint16)
	binary.LittleEndian.PutUint32(b[88:], math.MaxUint32)
	binary.LittleEndian.PutUint32(b[92:], math.MaxUint32)
	return b
}

type entryBody struct {
	dir      string
	memory   *semaphore.Weighted
	reserved int64
	data     bytes.Buffer
	file     *os.File
	borrowed bool
}

func (b *entryBody) Write(data []byte) (int, error) {
	if b.file == nil && int64(b.data.Len()+len(data)) <= b.reserved {
		return b.data.Write(data)
	}
	if b.file == nil {
		file, err := os.CreateTemp(b.dir, "media-")
		if err != nil {
			return 0, err
		}
		b.file = file
		if _, err = b.data.WriteTo(file); err != nil {
			return 0, err
		}
		b.releaseMemory()
	}
	return b.file.Write(data)
}

func (b *entryBody) releaseMemory() {
	if b.reserved > 0 {
		b.memory.Release(b.reserved)
		b.reserved = 0
	}
	b.data = bytes.Buffer{}
}

func (b *entryBody) close() {
	b.releaseMemory()
	if b.file != nil && !b.borrowed {
		_ = b.file.Close()
		_ = os.Remove(b.file.Name())
	}
}

func (b *entryBody) rewind() (int64, error) {
	if b.file == nil {
		return int64(b.data.Len()), nil
	}
	length, err := b.file.Seek(0, io.SeekCurrent)
	if err != nil {
		return 0, err
	}
	_, err = b.file.Seek(0, io.SeekStart)
	return length, err
}

type downloadBudget struct {
	limit    int64
	received atomic.Int64
	progress *transferProgress
}

func (b *downloadBudget) Write(p []byte) (int, error) {
	if b.received.Add(int64(len(p))) > b.limit {
		return 0, errors.New("media exceeds archive size limit")
	}
	if b.progress != nil {
		b.progress.signal()
	}
	return len(p), nil
}

type preparedEntry struct {
	zipEntry
	body *entryBody
	err  error
}

func (s storage) prepareEntry(ctx context.Context, item source, limit int64, dir string, memory *semaphore.Weighted, budget *downloadBudget) (entry preparedEntry) {

	var response *http.Response
	var err error
	if s.pool != nil {
		response, err = s.fetchArchive(ctx, item, limit)
	} else {
		response, err = s.get(ctx, item.URL)
	}
	if err != nil {
		return preparedEntry{err: err}
	}
	defer response.Body.Close()
	if response.ContentLength > limit {
		return preparedEntry{err: errors.New("media exceeds size limit")}
	}
	body := &entryBody{dir: dir, memory: memory}
	defer func() {
		if entry.err != nil {
			body.close()
		}
	}()
	initial := item.estimatedLength(limit)
	estimate := response.ContentLength
	if estimate < 0 {
		estimate = initial
	}
	if budget.progress != nil && estimate >= 0 {
		budget.progress.updateLength(initial, estimate)
	}
	if estimate > 0 && estimate <= limit && memory.TryAcquire(estimate) {
		body.reserved = estimate
		body.data.Grow(int(estimate))
	}
	checksum := crc32.NewIEEE()
	n, err := io.CopyBuffer(io.MultiWriter(budget, body, checksum), io.LimitReader(response.Body, limit+1), make([]byte, 128<<10))
	if err != nil {
		return preparedEntry{err: err}
	}
	if n > limit || (response.ContentLength >= 0 && n != response.ContentLength) {
		return preparedEntry{err: errors.New("invalid media length")}
	}
	if _, err = body.rewind(); err != nil {
		return preparedEntry{err: err}
	}
	if budget.progress != nil {
		budget.progress.updateLength(estimate, n)
	}
	return preparedEntry{zipEntry: zipEntry{name: item.Name, checksum: checksum.Sum32(), size: n, compressed: n}, body: body}
}

func appendEntry(sink *multipart, e preparedEntry, direct bool) (zipEntry, error) {
	e.offset = sink.total
	header := e.localHeader()
	size := e.compressed + int64(len(header))
	if size > sink.limit-sink.total {
		e.body.close()
		return e.zipEntry, errors.New("archive exceeds size limit")
	}
	var body io.Reader = bytes.NewReader(e.body.data.Bytes())
	if e.body.file != nil {
		body = e.body.file
		if e.body.borrowed {
			body = &spoolReader{file: e.body.file}
		}
	}
	reader := io.MultiReader(bytes.NewReader(header), body)
	if direct && size >= minMultipartPart && size <= directPartLimit && (len(sink.pending) == 0 || len(sink.pending) >= minMultipartPart) {
		if err := sink.submit(); err != nil {
			e.body.close()
			return e.zipEntry, err
		}
		sink.total += size
		return e.zipEntry, sink.submitReader(reader, size, e.body.close)
	}
	defer e.body.close()
	_, err := io.Copy(sink, reader)
	if err == nil && direct && len(sink.pending) >= minMultipartPart {
		err = sink.submit()
	}
	return e.zipEntry, err
}

func (s storage) buildArchive(ctx context.Context, key string, m manifest, limit int64, progress archiveProgress, saveSize sourceSize, cancelStage func(string)) (string, int64, error) {
	for _, item := range m.sources {
		if !safeMember(item.Name) || len(item.Name) > math.MaxUint16 {
			return "", 0, errors.New("invalid ZIP member name")
		}
	}
	dir, err := os.MkdirTemp("", "mv-export-")
	if err != nil {
		return "", 0, err
	}
	defer func() {
		if errors.Is(context.Cause(ctx), errCancelRequested) && cancelStage != nil {
			cancelStage("清除本地临时文件")
		}
		_ = os.RemoveAll(dir)
	}()
	if s.bundleIO != nil && m.bundle {
		if err := s.bundleSizes(ctx, m.sources, limit); err != nil {
			return "", 0, err
		}
	}
	upload, err := s.bucket.InitiateMultipartUpload(key, oss.ContentType("application/zip"), oss.WithContext(ctx))
	if err != nil {
		return "", 0, errors.New("OSS multipart initialization failed")
	}
	uploadCtx, cancel := context.WithCancelCause(ctx)
	bufferCount := fixedPartBuffers
	if s.bundleIO != nil && m.bundle {
		bufferCount = 2
	}
	buffers := make(chan []byte, bufferCount)
	for range bufferCount {
		buffers <- nil // Reserve a slot now and allocate its buffer on first use.
	}
	sourceCap := min(int64(sourceLimit), limit)
	if m.bundle {
		sourceCap = limit
	}
	tracker := &transferProgress{changed: make(chan struct{}, 1)}
	for _, item := range m.sources {
		if estimate := item.estimatedLength(sourceCap); estimate >= 0 {
			tracker.expected.Add(estimate)
		} else {
			tracker.unknown.Add(1)
		}
	}
	sink := &multipart{progress: tracker, ctx: uploadCtx, cancel: cancel, bucket: s.bucket, upload: upload, limit: limit, slots: make(chan struct{}, sourcesPerGroup), buffers: buffers}
	if m.bundle {
		sink.bundleIO = s.bundleIO
	}
	done, completing := false, false
	defer func() {
		cancel(nil)
		sink.wg.Wait()
		if !done {
			if errors.Is(context.Cause(uploadCtx), errCancelRequested) && cancelStage != nil {
				cancelStage("清理 OSS 上传分片")
			}
			cleanup, stop := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer stop()
			if err := s.bucket.AbortMultipartUpload(upload, oss.WithContext(cleanup)); err != nil {
				var serviceErr oss.ServiceError
				if !errors.As(err, &serviceErr) || serviceErr.Code != "NoSuchUpload" {
					log.Printf("abort multipart export %s: %v", key, err)
				}
			}
			if completing && errors.Is(context.Cause(uploadCtx), errCancelRequested) {
				if err := s.bucket.DeleteObject(key, oss.WithContext(cleanup)); err != nil {
					log.Printf("discard incomplete publication %s: %v", key, err)
				}
			}
		}
	}()
	groupSize := sourcesPerGroup
	var memoryLimit int64 = entryMemoryLimit
	if slots := poolCapacity(s); slots > 0 {
		groupSize = slots
		memoryLimit = 64 << 20
	}
	memory := semaphore.NewWeighted(memoryLimit)
	budget := &downloadBudget{limit: limit, progress: tracker}
	reportCtx, stopReports := context.WithCancel(uploadCtx)
	reportDone := make(chan struct{})
	go func() {
		defer close(reportDone)
		tracker.report(reportCtx, cancel, budget, progress)
	}()
	stopAndWait := func() {
		stopReports()
		<-reportDone
	}
	defer stopAndWait()
	// Keep room for any fixed-size parts as well as entry-aligned parts.
	direct := (limit+partSize-1)/partSize+int64(len(m.sources))+1 <= maxMultipartParts
	entries := make([]zipEntry, 0, len(m.sources)+1)
	for first := 0; first < len(m.sources); first += groupSize {
		last := min(first+groupSize, len(m.sources))
		groupErr := func() error {
			var files spoolFiles
			if s.jobs != nil {
				var err error
				files, err = s.bundleIO.reserve(uploadCtx, dir, m.sources[first:last], tracker)
				if err != nil {
					return err
				}
				defer files.close()
				defer sink.wg.Wait()
			}
			pending := make([]chan preparedEntry, last-first)
			for n, item := range m.sources[first:last] {
				pending[n] = make(chan preparedEntry, 1)
				go func(out chan preparedEntry) {
					var entry preparedEntry
					if files != nil {
						entry = s.prepareJobEntry(uploadCtx, item, sourceCap, files[n], budget)
					} else {
						entry = s.prepareEntry(uploadCtx, item, sourceCap, dir, memory, budget)
					}
					if entry.err != nil {
						cancel(entry.err)
					} else {
						tracker.count.Add(1)
						tracker.signal()
					}
					out <- entry
				}(pending[n])
			}
			defer func() {
				for _, out := range pending {
					if out != nil {
						if entry := <-out; entry.body != nil {
							entry.body.close()
						}
					}
				}
			}()
			for n, out := range pending {
				prepared := <-out
				pending[n] = nil
				if err := context.Cause(uploadCtx); err != nil {
					if prepared.body != nil {
						prepared.body.close()
					}
					return err
				}
				item := m.sources[first+n]
				entry, err := appendEntry(sink, prepared, direct && (m.bundle || strings.HasPrefix(item.Name, "videos/")))
				if err != nil {
					cancel(err)
					return err
				}
				entries = append(entries, entry)
				if item.Scope == "private" && item.Bytes == 0 {
					if err = saveSize(item, entry.size); err != nil {
						cancel(err)
						return err
					}
				}
			}
			sink.wg.Wait()
			return context.Cause(uploadCtx)
		}()
		if groupErr != nil {
			return "", 0, groupErr
		}
	}
	if !m.bundle {
		body := entryBody{dir: dir, memory: memory}
		const markdownBuffer = 256 << 10
		if memory.TryAcquire(markdownBuffer) {
			body.reserved = markdownBuffer
			body.data.Grow(markdownBuffer)
		}
		deflater, err := flate.NewWriter(&body, flate.DefaultCompression)
		if err != nil {
			body.close()
			return "", 0, err
		}
		_, writeErr := io.WriteString(deflater, m.markdown)
		err = errors.Join(writeErr, deflater.Close())
		if err != nil {
			body.close()
			return "", 0, err
		}
		length, err := body.rewind()
		if err != nil {
			body.close()
			return "", 0, err
		}
		md := zipEntry{name: "prompts.md", method: zip.Deflate, checksum: crc32.ChecksumIEEE([]byte(m.markdown)), size: int64(len(m.markdown)), compressed: length}
		entry, err := appendEntry(sink, preparedEntry{zipEntry: md, body: &body}, false)
		if err != nil {
			return "", 0, err
		}
		entries = append(entries, entry)
	}
	offset := sink.total
	for _, entry := range entries {
		if _, err = sink.Write(entry.centralHeader()); err != nil {
			return "", 0, err
		}
	}
	if _, err = sink.Write(zip64End(uint64(len(entries)), uint64(sink.total-offset), uint64(offset))); err != nil {
		return "", 0, err
	}
	tracker.zipBytes.Store(sink.total)
	if err = sink.submit(); err != nil {
		return "", 0, err
	}
	sink.wg.Wait()
	stopAndWait()
	if err = context.Cause(uploadCtx); err != nil {
		return "", 0, err
	}
	if err = progress(archiveSnapshot{count: len(m.sources), read: budget.received.Load(), uploaded: sink.total, archiveSize: sink.total}); err != nil {
		return "", 0, err
	}
	parts := make([]oss.UploadPart, len(sink.parts))
	for i, part := range sink.parts {
		parts[i] = *part
	}
	completing = true
	if _, err = s.bucket.CompleteMultipartUpload(upload, parts, oss.WithContext(uploadCtx)); err != nil {
		return "", 0, errors.New("OSS multipart completion failed")
	}
	done = true
	if sink.bundleIO != nil {
		log.Print("bundle OSS upload completed")
	}
	address := url.URL{Scheme: "https", Host: s.host, Path: "/" + key}
	return address.String(), sink.total, nil
}
