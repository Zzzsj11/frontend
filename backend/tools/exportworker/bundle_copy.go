package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"github.com/jackc/pgx/v5"
	"golang.org/x/sync/errgroup"
)

func retryOSS(ctx context.Context, fn func() error) error {
	for attempt := 0; ; attempt++ {
		err := fn()
		if err == nil || ctx.Err() != nil || attempt == 3 {
			return err
		}
		var service oss.ServiceError
		if errors.As(err, &service) && service.StatusCode < 500 && service.StatusCode != 408 && service.StatusCode != 429 && service.Code != "RequestTimeout" {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Duration(1<<attempt) * 250 * time.Millisecond):
		}
	}
}

func (s storage) writeBundlePart(ctx context.Context, upload oss.InitiateMultipartUploadResult, plan *bundlePlan, n int) (oss.UploadPart, error) {
	part := plan.parts[n]
	if part.direct {
		span := part.spans[0]
		child := plan.children[span.child]
		return s.bucket.UploadPartCopy(upload, s.bucket.BucketName, child.key, span.offset, span.length, n+1, oss.CopySourceIfMatch(child.tag), oss.WithContext(ctx))
	}
	var buf bytes.Buffer
	for _, span := range part.spans {
		if span.data != nil {
			buf.Write(span.data)
			continue
		}
		child := plan.children[span.child]
		body, err := s.bucket.GetObject(child.key, oss.Range(span.offset, span.offset+span.length-1), oss.IfMatch(child.tag), oss.WithContext(ctx))
		if err != nil {
			return oss.UploadPart{}, err
		}
		_, err = io.CopyN(&buf, limitedReader(ctx, body, s.bundleIO.receive), span.length)
		body.Close()
		if err != nil {
			return oss.UploadPart{}, err
		}
	}
	return s.bucket.UploadPart(upload, limitedReader(ctx, &buf, s.bundleIO.upload), part.size, n+1, oss.WithContext(ctx))
}

func (r repository) checkpoint(ctx context.Context, j job, cp copyCheckpoint) error {
	return r.locked(ctx, j, func(tx pgx.Tx) error {
		if err := ensureNotCancelling(ctx, tx, j.ID); err != nil {
			return err
		}
		t, err := tx.Exec(ctx, `update material_exports set input_snapshot=jsonb_set(input_snapshot::jsonb,'{_ossCopy}',$4::jsonb)::json,updated_at=now() where id=$1 and generation_job_id=$2 and user_id=$3 and deleted_at is null`, j.Export, j.ID, j.User, cp)
		if err == nil && t.RowsAffected() != 1 {
			return errLost
		}
		return err
	})
}

func (s storage) listBundleParts(ctx context.Context, u oss.InitiateMultipartUploadResult, p *bundlePlan) (map[int]oss.UploadPart, error) {
	found := map[int]oss.UploadPart{}
	marker := 0
	for {
		page, err := s.bucket.ListUploadedParts(u, oss.PartNumberMarker(marker), oss.WithContext(ctx))
		if err != nil {
			return nil, err
		}
		for _, part := range page.UploadedParts {
			i := part.PartNumber - 1
			if i < 0 || i >= len(p.parts) || int64(part.Size) != p.parts[i].size || part.ETag == "" {
				return nil, errors.New("invalid resumed bundle part")
			}
			found[i] = oss.UploadPart{PartNumber: i + 1, ETag: part.ETag}
		}
		if !page.IsTruncated {
			return found, nil
		}
		next, err := strconv.Atoi(page.NextPartNumberMarker)
		if err != nil || next <= marker {
			return nil, errors.New("invalid OSS part marker")
		}
		marker = next
	}
}

func (s storage) copyBundle(ctx context.Context, r repository, j job, key string, m manifest, p *bundlePlan, report archiveProgress) (string, int64, error) {
	cp := m.checkpoint
	if cp.UploadID != "" {
		prefix := key[:strings.LastIndex(key, "/")+1] + j.Export + "-"
		if !strings.HasPrefix(cp.Key, prefix) || !safeMember(cp.Key) {
			return "", 0, errors.New("invalid bundle checkpoint")
		}
		key = cp.Key
	}
	address := url.URL{Scheme: "https", Host: s.host, Path: "/" + key}
	upload := oss.InitiateMultipartUploadResult{Key: key, UploadID: cp.UploadID, Bucket: s.bucket.BucketName}
	existing := map[int]oss.UploadPart{}
	var err error
	if upload.UploadID != "" {
		err = retryOSS(ctx, func() error { var e error; existing, e = s.listBundleParts(ctx, upload, p); return e })
		if err != nil {
			var se oss.ServiceError
			if !errors.As(err, &se) || se.Code != "NoSuchUpload" {
				return "", 0, err
			}
			h, e := s.bucket.GetObjectDetailedMeta(key, oss.WithContext(ctx))
			if e == nil && h.Get("X-Oss-Meta-Mv-Export") == j.Export && h.Get("Content-Length") == strconv.FormatInt(p.size, 10) {
				return address.String(), p.size, nil
			}
			if e == nil || !errors.As(e, &se) || se.StatusCode != 404 {
				return "", 0, errors.New("unable to verify prior bundle completion")
			}
			upload.UploadID = ""
			existing = map[int]oss.UploadPart{}
		}
	}
	if upload.UploadID == "" {
		upload, err = s.bucket.InitiateMultipartUpload(key, oss.ContentType("application/zip"), oss.Meta("mv-export", j.Export), oss.WithContext(ctx))
		if err != nil {
			return "", 0, err
		}
		err = r.checkpoint(ctx, j, copyCheckpoint{key, upload.UploadID})
	}
	completed := false
	defer func() {
		// A killed caller resumes from OSS ListParts with its original upload ID.
		// Lease loss transfers ownership of the same upload to the next worker.
		if !completed && !errors.Is(context.Cause(ctx), errLost) && !errors.Is(err, errLost) {
			cleanup, stop := context.WithTimeout(context.Background(), 20*time.Second)
			defer stop()
			if abortErr := s.bucket.AbortMultipartUpload(upload, oss.WithContext(cleanup)); abortErr != nil {
				log.Printf("bundle %s multipart cleanup failed", j.Export)
			}
		}
	}()
	if err != nil {
		return "", 0, err
	}
	log.Printf("bundle %s OSS copy parts=%d resumed=%d", j.Export, len(p.parts), len(existing))
	parts := make([]oss.UploadPart, len(p.parts))
	counts := make([]int64, len(p.children))
	var mutex sync.Mutex
	var snap archiveSnapshot
	snap.expected = p.size
	advance := func(i int) error {
		mutex.Lock()
		defer mutex.Unlock()
		for _, span := range p.parts[i].spans {
			if span.data != nil {
				continue
			}
			counts[span.child] += span.length
			if counts[span.child] == p.children[span.child].size {
				snap.count++
			}
		}
		snap.read += p.parts[i].size
		snap.uploaded = snap.read
		return report(snap)
	}
	group, work := errgroup.WithContext(ctx)
	group.SetLimit(4)
	for i := range parts {
		if work.Err() != nil {
			break
		}
		group.Go(func() error {
			if part, ok := existing[i]; ok {
				parts[i] = part
				return advance(i)
			}
			select {
			case s.bundleIO.copies <- struct{}{}:
			case <-work.Done():
				return work.Err()
			}
			defer func() { <-s.bundleIO.copies }()
			tries := 0
			err := retryOSS(work, func() error {
				tries++
				if tries > 1 {
					log.Printf("bundle %s retry part=%d attempt=%d", j.Export, i+1, tries)
				}
				var e error
				parts[i], e = s.writeBundlePart(work, upload, p, i)
				return e
			})
			if err != nil {
				return err
			}
			return advance(i)
		})
	}
	if err = group.Wait(); err != nil {
		return "", 0, err
	}
	if err = ctx.Err(); err != nil {
		return "", 0, err
	}
	snap.archiveSize = p.size
	if err = report(snap); err != nil {
		return "", 0, err
	}
	_, err = s.bucket.CompleteMultipartUpload(upload, parts, oss.WithContext(ctx))
	if err != nil {
		// OSS may have committed before the response was interrupted.
		h, e := s.bucket.GetObjectDetailedMeta(key, oss.WithContext(ctx))
		if e != nil || h.Get("X-Oss-Meta-Mv-Export") != j.Export || h.Get("Content-Length") != fmt.Sprint(p.size) {
			return "", 0, err
		}
	}
	completed = true
	log.Printf("bundle %s OSS copy completed bytes=%d", j.Export, p.size)
	return address.String(), p.size, nil
}
