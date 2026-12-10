package main

import (
	"golang.org/x/sys/unix"
	"os"
)

func allocateSpool(f *os.File, n int64) error {
	return unix.FcntlFstore(f.Fd(), unix.F_PREALLOCATE, &unix.Fstore_t{Flags: unix.F_ALLOCATEALL, Posmode: unix.F_PEOFPOSMODE, Length: n})
}
func flushSpool(f *os.File, offset, n int64) error { return f.Sync() }

func dropSpoolCache(f *os.File, offset, n int64) {}
