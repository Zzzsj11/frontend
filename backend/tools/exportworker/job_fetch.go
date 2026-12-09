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
func (s storage) prepareJobEntry(ctx context.Context, item source, limit int64, file *os.File, budget *downloadBudget) (entry preparedEntry) {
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
		if _, err = file.Seek(0, io.SeekStart); err != nil {
			return localJobError(err)
		}
		body := &entryBody{file: file, borrowed: true}
		checksum := crc32.NewIEEE()
		counter := zipBudget{budget: budget, high: &high}
		stream := limitedReader(ctx, timedStream{c}, s.bundleIO.receive)
		writer := io.MultiWriter(file, checksum, &counter)
		for offset := int64(0); offset < header.Length; {
			chunk := min(int64(partSize), header.Length-offset)
			if _, err = io.CopyN(writer, stream, chunk); err != nil {
				return err
			}
			if err = flushSpool(file, offset, chunk); err != nil {
				return localJobError(err)
			}
			offset += chunk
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
