package main

import (
	"archive/zip"
	"bytes"
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"math"
	"net/url"
	"strings"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"golang.org/x/sync/errgroup"
	"golang.org/x/sync/semaphore"
)

type videoPart struct {
	body   []byte
	record []byte
	length int64
}

func splitEntry(archive []byte) (videoPart, error) {
	if len(archive) < 22 {
		return videoPart{}, errors.New("short ZIP entry")
	}
	end := archive[len(archive)-22:]
	offset := int(binary.LittleEndian.Uint32(end[16:]))
	if binary.LittleEndian.Uint32(end) != 0x06054b50 || offset < 30 || offset > len(archive)-22-46 {
		return videoPart{}, errors.New("invalid ZIP entry footer")
	}
	record := bytes.Clone(archive[offset : len(archive)-22])
	if binary.LittleEndian.Uint32(record) != 0x02014b50 {
		return videoPart{}, errors.New("invalid central record")
	}
	return videoPart{archive[:offset], record, int64(offset)}, nil
}
func (s storage) entry(ctx context.Context, item source) (videoPart, error) {
	response, err := s.get(ctx, item.URL)
	if err != nil {
		return videoPart{}, err
	}
	defer response.Body.Close()
	if response.ContentLength >= 0 && response.ContentLength != item.Bytes {
		return videoPart{}, errSourceSizeChanged
	}
	var buffer bytes.Buffer
	buffer.Grow(int(item.Bytes) + 4096)
	z := zip.NewWriter(&buffer)
	w, err := z.CreateHeader(&zip.FileHeader{Name: item.Name, Method: zip.Store})
	if err != nil {
		return videoPart{}, err
	}
	downloaded, err := io.CopyBuffer(w, io.LimitReader(response.Body, item.Bytes+1), make([]byte, 128<<10))
	if err != nil {
		return videoPart{}, err
	}
	if downloaded != item.Bytes {
		return videoPart{}, errSourceSizeChanged
	}
	if err = z.Close(); err != nil {
		return videoPart{}, err
	}
	return splitEntry(buffer.Bytes())
}
func markdownEntry(text string) (videoPart, error) {
	var buffer bytes.Buffer
	z := zip.NewWriter(&buffer)
	w, err := z.Create("prompts.md")
	if err != nil {
		return videoPart{}, err
	}
	if _, err = io.WriteString(w, text); err != nil {
		return videoPart{}, err
	}
	if err = z.Close(); err != nil {
		return videoPart{}, err
	}
	return splitEntry(buffer.Bytes())
}

func footer(entries []videoPart, offset int64) ([]byte, error) {
	if len(entries) >= math.MaxUint16 {
		return nil, errors.New("too many ZIP entries")
	}
	var recordOffset int64
	var central bytes.Buffer
	for _, item := range entries {
		if recordOffset >= math.MaxUint32 || len(item.record) < 46 {
			return nil, errors.New("ZIP32 directory limit")
		}
		binary.LittleEndian.PutUint32(item.record[42:46], uint32(recordOffset))
		central.Write(item.record)
		recordOffset += item.length
	}
	if recordOffset != offset || offset >= math.MaxUint32 {
		return nil, errors.New("ZIP32 offset limit")
	}
	var end [22]byte
	binary.LittleEndian.PutUint32(end[:], 0x06054b50)
	binary.LittleEndian.PutUint16(end[8:], uint16(len(entries)))
	binary.LittleEndian.PutUint16(end[10:], uint16(len(entries)))
	binary.LittleEndian.PutUint32(end[12:], uint32(central.Len()))
	binary.LittleEndian.PutUint32(end[16:], uint32(offset))
	central.Write(end[:])
	return central.Bytes(), nil
}

const videosPerGroup = 30
const maxGroupBytes = 512 << 20
const maxTailBytes = 32 << 20

var errSourceSizeChanged = errors.New("source length changed")

// Select the per-video path only when the ZIP32 layout and in-memory buffers
// can be bounded up front. Older or mixed-storage packages use the stream writer.
func (s storage) videoCount(m manifest, limit int64) int {
	if m.bundle || len(m.sources)+1 >= math.MaxUint16 || len(m.markdown) > maxTailBytes {
		return 0
	}
	var tail, total int64
	videos := 0
	for _, item := range m.sources {
		u, err := url.Parse(item.URL)
		if err != nil || u.Scheme != "https" || u.Host != s.host || u.User != nil ||
			!strings.HasPrefix(u.Path, "/"+s.prefix+"/") || u.RawQuery != "" || u.Fragment != "" ||
			!safeMember(item.Name) || len(item.Name) > 1024 || item.Bytes <= 0 || item.Bytes > sourceLimit {
			return 0
		}
		reserved := item.Bytes + 4096
		total += reserved
		if strings.HasPrefix(item.Name, "videos/") {
			if tail != 0 || item.Bytes < 100<<10 || videos >= 9999 {
				return 0
			}
			videos++
		} else {
			tail += reserved
			if tail+int64(len(m.markdown)) > maxTailBytes {
				return 0
			}
		}
	}
	if total+int64(len(m.markdown))+4096 >= min(limit, int64(math.MaxUint32)) {
		return 0
	}
	return videos
}

func (s storage) buildArchive(ctx context.Context, key string, m manifest, limit int64, progress archiveProgress, saveSize sourceSize) (string, int64, error) {
	if videos := s.videoCount(m, limit); videos > 0 {
		address, size, err := s.byVideo(ctx, key, m, videos, limit, progress)
		if !errors.Is(err, errSourceSizeChanged) {
			return address, size, err
		}
	}
	return s.archive(ctx, key, m, limit, progress, saveSize)
}

func (s storage) byVideo(ctx context.Context, key string, m manifest, videos int, limit int64, progress archiveProgress) (string, int64, error) {
	upload, err := s.bucket.InitiateMultipartUpload(key, oss.ContentType("application/zip"), oss.WithContext(ctx))
	if err != nil {
		return "", 0, errors.New("OSS multipart initialization failed")
	}
	done := false
	defer func() {
		if !done {
			cleanup, stop := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
			defer stop()
			_ = s.bucket.AbortMultipartUpload(upload, oss.WithContext(cleanup))
		}
	}()
	videoRecords := make([]videoPart, videos)
	parts := make([]oss.UploadPart, videos+1)
	var tail bytes.Buffer
	var tailRecords []videoPart
	var totalBytes int64
	buffers := semaphore.NewWeighted(maxGroupBytes)
	work, workCtx := errgroup.WithContext(ctx)
	work.Go(func() error {
		for first := 0; first < videos; first += videosPerGroup {
			last := min(first+videosPerGroup, videos)
			batch, batchCtx := errgroup.WithContext(workCtx)
			for n := first; n < last; n++ {
				batch.Go(func() error {
					item := m.sources[n]
					reservation := item.Bytes + 4096
					if err := buffers.Acquire(batchCtx, reservation); err != nil {
						return err
					}
					defer buffers.Release(reservation)
					packed, err := s.entry(batchCtx, item)
					if err != nil {
						return err
					}
					part, err := s.bucket.UploadPart(upload, bytes.NewReader(packed.body), packed.length, n+1, oss.WithContext(batchCtx))
					if err != nil || part.ETag == "" {
						return fmt.Errorf("OSS part %d failed", n+1)
					}
					parts[n] = part
					packed.body = nil
					videoRecords[n] = packed
					return nil
				})
			}
			if err := batch.Wait(); err != nil {
				return err
			}
			for _, item := range m.sources[first:last] {
				totalBytes += item.Bytes
			}
			if err := progress(last, totalBytes, 0); err != nil {
				return err
			}
		}
		return nil
	})
	work.Go(func() error {
		for _, item := range m.sources[videos:] {
			packed, err := s.entry(workCtx, item)
			if err != nil {
				return err
			}
			tail.Write(packed.body)
			packed.body = nil
			tailRecords = append(tailRecords, packed)
		}
		markdown, err := markdownEntry(m.markdown)
		if err != nil {
			return err
		}
		tail.Write(markdown.body)
		markdown.body = nil
		tailRecords = append(tailRecords, markdown)
		return nil
	})
	if err = work.Wait(); err != nil {
		return "", 0, err
	}
	records := append(videoRecords, tailRecords...)
	var length int64
	for _, item := range records {
		length += item.length
	}
	directory, err := footer(records, length)
	if err != nil {
		return "", 0, err
	}
	length += int64(len(directory))
	if length > limit {
		return "", 0, errors.New("archive exceeds size limit")
	}
	tail.Write(directory)
	part, err := s.bucket.UploadPart(upload, bytes.NewReader(tail.Bytes()), int64(tail.Len()), videos+1, oss.WithContext(ctx))
	if err != nil || part.ETag == "" {
		return "", 0, errors.New("OSS final part failed")
	}
	parts[videos] = part
	for _, item := range m.sources[videos:] {
		totalBytes += item.Bytes
	}
	if err = progress(len(m.sources), totalBytes, length); err != nil {
		return "", 0, err
	}
	if _, err = s.bucket.CompleteMultipartUpload(upload, parts, oss.WithContext(ctx)); err != nil {
		return "", 0, errors.New("OSS multipart completion failed")
	}
	done = true
	address := url.URL{Scheme: "https", Host: s.host, Path: "/" + key}
	return address.String(), length, nil
}
