package main

import (
	"archive/zip"
	"bytes"
	"context"
	"errors"
	"fmt"
	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"hash/crc32"
	"io"
	"testing"
)

func TestBundlePlanPreservesSmallAndLargeMembers(t *testing.T) {
	s := storage{host: "bucket.example", prefix: "mv/test"}
	var inputs []source
	var payloads [][]byte
	for i, n := range []int{97, 102400, 240000, 700, 524288, 512} {
		body := bytes.Repeat([]byte{byte(i + 1)}, n)
		inputs = append(inputs, source{URL: fmt.Sprintf("https://bucket.example/mv/test/users/u/exports/%d", i), Name: fmt.Sprintf("素材%d.zip", i), Bytes: int64(n), Identity: &archiveIdentity{crc32.ChecksumIEEE(body), "etag"}})
		payloads = append(payloads, body)
	}
	p, e := s.planBundle("u", inputs, 1<<30)
	if e != nil {
		t.Fatal(e)
	}
	var archive bytes.Buffer
	for i, part := range p.parts {
		if i+1 < len(p.parts) && part.size < minOSSPart {
			t.Fatalf("short non-final part %d", i)
		}
		for _, span := range part.spans {
			if span.data != nil {
				archive.Write(span.data)
			} else {
				archive.Write(payloads[span.child][span.offset : span.offset+span.length])
			}
		}
	}
	z, e := zip.NewReader(bytes.NewReader(archive.Bytes()), int64(archive.Len()))
	if e != nil {
		t.Fatal(e)
	}
	if len(z.File) != len(inputs) || p.size != int64(archive.Len()) {
		t.Fatal("invalid layout")
	}
	for i, f := range z.File {
		r, e := f.Open()
		if e != nil {
			t.Fatal(e)
		}
		b, e := io.ReadAll(r)
		r.Close()
		if e != nil || !bytes.Equal(b, payloads[i]) || f.Name != inputs[i].Name {
			t.Fatal("mismatching member", i)
		}
	}
	if _, e = s.planBundle("other", inputs, 1<<30); e == nil {
		t.Fatal("cross-user source accepted")
	}
	legacy := inputs[0]
	legacy.Identity = nil
	if plan, e := s.planBundle("u", []source{legacy}, 1<<30); plan != nil || e != nil {
		t.Fatal("legacy streaming path lost")
	}
}

func TestBundlePartRetry(t *testing.T) {
	n := 0
	err := retryOSS(context.Background(), func() error {
		n++
		if n == 1 {
			return oss.ServiceError{StatusCode: 503}
		}
		return nil
	})
	if n != 2 || err != nil {
		t.Fatal(n, err)
	}
	n = 0
	err = retryOSS(context.Background(), func() error { n++; return oss.ServiceError{StatusCode: 412} })
	var e oss.ServiceError
	if n != 1 || !errors.As(err, &e) {
		t.Fatal("changed source retried")
	}
}
