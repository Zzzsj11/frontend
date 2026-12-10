package main

import (
	"context"
	"errors"
	"golang.org/x/sys/unix"
	"testing"
	"time"
)

func TestSpoolWaitResumesWithoutTakingJobSlots(t *testing.T) {
	dir := t.TempDir()
	ctl := &bundleIO{floor: 1 << 60}
	p := &transferProgress{changed: make(chan struct{}, 1)}
	items := []source{{Bytes: 1 << 20}, {Bytes: 2 << 20}}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	result := make(chan error, 1)
	go func() { files, err := ctl.reserve(ctx, dir, items, p); files.close(); result <- err }()
	select {
	case <-p.changed:
	case <-ctx.Done():
		t.Fatal("never queued")
	}
	if !p.waitDisk.Load() {
		t.Fatal("missing wait state")
	}
	ctl.mu.Lock()
	ctl.floor = 0
	ctl.mu.Unlock()
	if err := <-result; err != nil || p.waitDisk.Load() {
		t.Fatalf("resume: %v", err)
	}
	ctl.floor = 1 << 60
	if _, err := ctl.tryReserve(dir, items); !errors.Is(err, unix.ENOSPC) {
		t.Fatal(err)
	}
	cancelled, stop := context.WithCancel(context.Background())
	stop()
	if _, err := ctl.reserve(cancelled, dir, items, p); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}
