package main

import (
	"context"
	"errors"
	"hash/crc32"
	"io"
	"os"
)

// Charge each byte position once even when Kubernetes retries a partial transfer.
type zipBudget struct {
	budget *downloadBudget
	offset int64
	high   *int64
}

func (w *zipBudget) Write(p []byte) (int, error) {
	w.offset += int64(len(p))
	if w.offset > *w.high {
		n := w.offset - *w.high
		if _, err := w.budget.Write(p[len(p)-int(n):]); err != nil {
			return 0, localJobError(err)
		}
		*w.high = w.offset
	}
	return len(p), nil
}
func (s storage) prepareJobEntry(ctx context.Context, item source, limit int64, dir string, budget *downloadBudget) (entry preparedEntry) {
	var high int64
	err := s.jobs.execute(ctx, "fetch", func(ctx context.Context, c *jobConn) error {
		signed, err := s.poolSource(item)
		if err != nil {
			return localJobError(err)
		}
		if err = writeJobRequest(c, "fetch", packageRequest{Limit: limit, Assets: []source{signed}}); err != nil {
			return err
		}
		var header zipHeader
		if err = c.receive(&header, 1024); err != nil {
			return err
		}
		if header.Length <= 0 || header.Length > limit || (item.Bytes > 0 && item.Bytes != header.Length) {
			return localJobError(errors.New("unexpected ZIP length"))
		}
		file, err := os.CreateTemp(dir, "child-zip-")
		if err != nil {
			return localJobError(err)
		}
		body := &entryBody{file: file}
		defer func() {
			if entry.body == nil {
				body.close()
			}
		}()
		checksum := crc32.NewIEEE()
		counter := zipBudget{budget: budget, high: &high}
		if _, err = io.CopyN(io.MultiWriter(file, checksum, &counter), timedStream{c}, header.Length); err != nil {
			return err
		}
		if _, err = body.rewind(); err != nil {
			return localJobError(err)
		}
		if budget.progress != nil {
			budget.progress.updateLength(item.estimatedLength(limit), header.Length)
		}
		entry = preparedEntry{zipEntry: zipEntry{name: item.Name, size: header.Length, compressed: header.Length, checksum: checksum.Sum32()}, body: body}
		return nil
	})
	entry.err = err
	return entry
}
