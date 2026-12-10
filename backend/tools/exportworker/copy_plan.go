package main

import (
	"errors"
	"math"
	"net/url"
	"strings"
)

type archiveIdentity struct {
	CRC32 uint32 `json:"crc32"`
	ETag  string `json:"etag"`
}
type copyCheckpoint struct{ Key, UploadID string }
type copyChild struct {
	key, tag string
	size     int64
}
type zipSpan struct {
	data           []byte
	child          int
	offset, length int64
}
type bundlePart struct {
	spans  []zipSpan
	size   int64
	direct bool
}
type bundlePlan struct {
	children []copyChild
	parts    []bundlePart
	size     int64
}

const prefixPart = 128 << 10
const minOSSPart = 100 << 10
const copyChunk = 64 << 20

// Legacy manifests have no checksum for the complete child ZIP. They retain the
// streaming path, which obtains it while reading the immutable source.
func (s storage) planBundle(user string, items []source, limit int64) (*bundlePlan, error) {
	p := &bundlePlan{}
	owned := s.prefix + "/users/" + user + "/exports/"
	seen := map[string]bool{}
	for _, item := range items {
		if item.Identity == nil || item.Identity.ETag == "" || item.Bytes <= 0 {
			return nil, nil
		}
		u, err := url.Parse(item.URL)
		if err != nil || u.Scheme != "https" || u.Host != s.host || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
			return nil, errors.New("invalid bundle source URL")
		}
		key := strings.TrimPrefix(u.Path, "/")
		if !safeMember(key) || !strings.HasPrefix(key, owned) || !safeMember(item.Name) || len(item.Name) > math.MaxUint16 || seen[item.Name] {
			return nil, errors.New("invalid bundle member")
		}
		seen[item.Name] = true
		p.children = append(p.children, copyChild{key, item.Identity.ETag, item.Bytes})
	}
	var pending bundlePart
	var central []byte
	flush := func() {
		if pending.size > 0 {
			p.parts = append(p.parts, pending)
			pending = bundlePart{}
		}
	}
	appendSpan := func(span zipSpan) { pending.spans = append(pending.spans, span); pending.size += span.length }
	literal := func(data []byte) { appendSpan(zipSpan{data: data, length: int64(len(data))}) }
	for i, item := range items {
		entry := zipEntry{name: item.Name, size: item.Bytes, compressed: item.Bytes, checksum: item.Identity.CRC32, offset: p.size}
		header := entry.localHeader()
		if int64(len(header)) > limit-p.size || item.Bytes > limit-p.size-int64(len(header)) {
			return nil, errors.New("bundle exceeds limit")
		}
		p.size += int64(len(header)) + item.Bytes
		central = append(central, entry.centralHeader()...)
		literal(header)
		take := min(item.Bytes, max(0, prefixPart-pending.size))
		if item.Bytes-take < minOSSPart {
			take = item.Bytes
		}
		if take > 0 {
			appendSpan(zipSpan{child: i, length: take})
		}
		if pending.size >= prefixPart {
			flush()
		}
		for off := take; off < item.Bytes; {
			size := min(int64(copyChunk), item.Bytes-off)
			if item.Bytes-off-size < minOSSPart {
				size = item.Bytes - off
			}
			p.parts = append(p.parts, bundlePart{spans: []zipSpan{{child: i, offset: off, length: size}}, size: size, direct: true})
			off += size
		}
	}
	tail := append(central, zip64End(uint64(len(items)), uint64(len(central)), uint64(p.size))...)
	if int64(len(tail)) > limit-p.size {
		return nil, errors.New("ZIP directory exceeds limit")
	}
	literal(tail)
	flush()
	p.size += int64(len(tail))
	if len(p.parts) > maxMultipartParts {
		return nil, nil
	}
	return p, nil
}
