package main

import (
	"context"
	"fmt"
	"sync/atomic"
	"time"
)

type archiveSnapshot struct {
	count                                           int
	read, expected, uploaded, zipBytes, archiveSize int64
	hasUnknownSize, waitDisk                        bool
}

type archiveProgress func(archiveSnapshot) error

type transferProgress struct {
	waitDisk atomic.Bool
	changed  chan struct{}
	count    atomic.Int64
	expected atomic.Int64
	unknown  atomic.Int64
	uploaded atomic.Int64
	zipBytes atomic.Int64
}

// estimatedLength 返回有效的已知长度，使用 -1 表示目前未知。
func (s source) estimatedLength(limit int64) int64 {
	if s.Bytes > 0 && s.Bytes <= limit {
		return s.Bytes
	}
	return -1
}

// signal 向容量为一的通道发唤醒信号。已有信号时直接返回，读取与上传可以继续。
func (p *transferProgress) signal() {
	select {
	case p.changed <- struct{}{}:
	default:
	}
}

// updateLength 用新长度修正预估总量，并记录原先未知的素材如今已经得到长度。
func (p *transferProgress) updateLength(before, after int64) {
	p.expected.Add(max(0, after) - max(0, before))
	if before < 0 && after >= 0 {
		p.unknown.Add(-1)
	}
}

// report 合并高频传输事件并定期取原子计数快照。进度持久化失败会取消整包处理。
func (p *transferProgress) report(ctx context.Context, cancel context.CancelCauseFunc, budget *downloadBudget, publish archiveProgress) {
	for {
		select {
		case <-ctx.Done():
			return
		case <-p.changed:
		}
		// Coalesce incoming disk and network events without blocking any transfer.
		timer := time.NewTimer(250 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-timer.C:
		}
		select {
		case <-p.changed:
		default:
		}
		if ctx.Err() != nil {
			return
		}
		snapshot := archiveSnapshot{
			waitDisk: p.waitDisk.Load(), count: int(p.count.Load()), read: budget.received.Load(), expected: p.expected.Load(),
			uploaded: p.uploaded.Load(), zipBytes: p.zipBytes.Load(), hasUnknownSize: p.unknown.Load() > 0,
		}
		if err := publish(snapshot); err != nil {
			cancel(err)
			return
		}
	}
}

// display 用读取和 OSS 已确认上传字节计算展示进度，最终合并前保留 95% 确认阶段。
func (p archiveSnapshot) display(total int) (int, string) {
	if p.archiveSize > 0 {
		return 95, "正在确认素材包"
	}
	readPoints := 60 * p.count / max(1, total)
	uploadPoints := 0
	if !p.hasUnknownSize && p.expected > 0 {
		if p.count < total {
			readPoints = min(59, int(60*min(p.read, p.expected)/p.expected))
		}
		uploadPoints = min(28, int(29*min(p.uploaded, p.expected)/p.expected))
	}
	if p.zipBytes > 0 {
		uploadPoints = int(29 * min(p.uploaded, p.zipBytes) / p.zipBytes)
	}
	const mib = 1 << 20
	if p.count == total {
		return 5 + readPoints + uploadPoints, fmt.Sprintf("正在打包并上传，OSS 已确认 %.1f MiB", float64(p.uploaded)/mib)
	}
	if p.waitDisk {
		return 5 + readPoints + uploadPoints, "等待临时磁盘空间"
	}
	return 5 + readPoints + uploadPoints, fmt.Sprintf("已读取 %.1f MiB（%d/%d 份），OSS 已确认 %.1f MiB",
		float64(p.read)/mib, p.count, total, float64(p.uploaded)/mib)
}
