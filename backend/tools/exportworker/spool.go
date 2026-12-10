package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"golang.org/x/sys/unix"
	"golang.org/x/time/rate"
)

type bundleIO struct {
	copies          chan struct{}
	receive, upload *rate.Limiter
	floor           int64
	// Serialize the free-space check and physical allocation for all bundles.
	mu sync.Mutex
}

func newBundleIO() (*bundleIO, error) {
	receive, err := number("EXPORT_BUNDLE_RECEIVE_MIB_S", 64, 0, 4096)
	if err != nil {
		return nil, err
	}
	upload, err := number("EXPORT_BUNDLE_UPLOAD_MIB_S", 64, 0, 4096)
	if err != nil {
		return nil, err
	}
	floor, err := number("EXPORT_TEMP_RESERVE_MB", 1024, 1, 1<<24)
	if err != nil {
		return nil, err
	}
	limiter := func(speed int) *rate.Limiter {
		if speed == 0 {
			return nil
		}
		return rate.NewLimiter(rate.Limit(int64(speed)<<20), 256<<10)
	}
	log.Printf("bundle transfer settings: receive=%d MiB/s upload=%d MiB/s minimum free=%d MiB", receive, upload, floor)
	return &bundleIO{copies: make(chan struct{}, 4), receive: limiter(receive), upload: limiter(upload), floor: int64(floor) << 20}, nil
}

func limitedReader(ctx context.Context, r io.Reader, limiter *rate.Limiter) io.Reader {
	if limiter == nil {
		return r
	}
	return pacedBody{io.NopCloser(r), ctx, limiter}
}

func (s storage) bundleSizes(ctx context.Context, items []source, limit int64) error {
	var total int64
	for i := range items {
		item := &items[i]
		if item.Bytes <= 0 {
			// Older manifests only recorded the URL. The same bucket restriction as
			// the fetch Pod applies before resolving the object's length.
			u, err := url.Parse(item.URL)
			if err != nil || u.Scheme != "https" || u.Host != s.host || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
				return errors.New("invalid child archive URL")
			}
			key := strings.TrimPrefix(u.Path, "/")
			if !safeMember(key) || !strings.HasPrefix(key, s.prefix+"/") {
				return errors.New("invalid child archive key")
			}
			meta, err := s.bucket.GetObjectMeta(key, oss.WithContext(ctx))
			if err != nil {
				return fmt.Errorf("child archive metadata: %w", err)
			}
			item.Bytes, err = strconv.ParseInt(meta.Get("Content-Length"), 10, 64)
			if err != nil {
				return err
			}
		}
		if item.Bytes <= 0 || item.Bytes > limit-total {
			return errors.New("child archives exceed bundle size limit")
		}
		total += item.Bytes
	}
	return nil
}

type spoolFiles []*os.File

func (files spoolFiles) close() {
	for _, f := range files {
		if f != nil {
			f.Close()
		}
	}
}

func (b *bundleIO) tryReserve(dir string, items []source) (spoolFiles, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	var fs unix.Statfs_t
	if err := unix.Statfs(dir, &fs); err != nil {
		return nil, err
	}
	free := int64(fs.Bavail)*int64(fs.Bsize) - b.floor
	for _, item := range items {
		free -= item.Bytes
		if free < 0 {
			return nil, unix.ENOSPC
		}
	}
	var files spoolFiles
	for _, item := range items {
		f, err := os.CreateTemp(dir, "child-zip-")
		if err == nil {
			files = append(files, f)
			// Unlinked files also release their disk reservations on process death.
			if err = os.Remove(f.Name()); err == nil {
				err = allocateSpool(f, item.Bytes)
			}
		}
		if err != nil {
			files.close()
			return nil, err
		}
	}
	// Filesystems allocate in blocks. Preserve the floor after rounding too.
	if err := unix.Statfs(dir, &fs); err != nil {
		files.close()
		return nil, err
	}
	if int64(fs.Bavail)*int64(fs.Bsize) < b.floor {
		files.close()
		return nil, unix.ENOSPC
	}
	return files, nil
}

func (b *bundleIO) reserve(ctx context.Context, dir string, items []source, progress *transferProgress) (spoolFiles, error) {
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		files, err := b.tryReserve(dir, items)
		if !errors.Is(err, unix.ENOSPC) && !errors.Is(err, unix.EDQUOT) {
			if progress.waitDisk.Swap(false) {
				progress.signal()
			}
			return files, err
		}
		if !progress.waitDisk.Swap(true) {
			log.Print("bundle waiting for spool space")
			progress.signal()
		}
		select {
		case <-ctx.Done():
			return nil, context.Cause(ctx)
		case <-time.After(time.Second):
		}
	}
}

// Release clean read-ahead pages after their bytes have entered the multipart
// writer. Retain the disk reservation until all uploads in this group finish.
type spoolReader struct {
	file            *os.File
	offset, dropped int64
}

func (r *spoolReader) Read(buf []byte) (int, error) {
	n, err := r.file.Read(buf)
	r.offset += int64(n)
	if r.offset-r.dropped >= partSize || err == io.EOF {
		if r.offset > r.dropped {
			dropSpoolCache(r.file, r.dropped, r.offset-r.dropped)
			r.dropped = r.offset
		}
	}
	return n, err
}
