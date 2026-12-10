package main

import (
	"golang.org/x/sys/unix"
	"os"
)

func allocateSpool(f *os.File, n int64) error {
	return unix.Fallocate(int(f.Fd()), unix.FALLOC_FL_KEEP_SIZE, 0, n)
}

// Flush only this child's staged chunks. Hint that clean pages may be evicted
// while the remaining ZIPs arrive, without altering the host page cache policy.
func flushSpool(f *os.File, offset, n int64) error {
	if err := unix.Fdatasync(int(f.Fd())); err != nil {
		return err
	}
	dropSpoolCache(f, offset, n)
	return nil
}

func dropSpoolCache(f *os.File, offset, n int64) {
	_ = unix.Fadvise(int(f.Fd()), offset, n, unix.FADV_DONTNEED)
}
