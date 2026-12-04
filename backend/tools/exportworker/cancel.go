package main

import (
	"context"
	"errors"
	"log"
	"net/url"
	"strings"
	"time"

	"github.com/aliyun/aliyun-oss-go-sdk/oss"
	"github.com/jackc/pgx/v5"
)

func (r repository) watchCancellation(ctx context.Context, j job, cancel context.CancelCauseFunc) {
	for ctx.Err() == nil {
		open, stop := context.WithTimeout(ctx, 2*time.Second)
		conn, err := pgx.ConnectConfig(open, r.db.Config().ConnConfig.Copy())
		if err == nil {
			_, err = conn.Exec(open, "LISTEN material_export_cancel")
		}
		stop()
		// Subscribe first, then check durable state to cover notifications sent before LISTEN.
		if r.checkCancellation(ctx, j, cancel) && conn != nil {
			for err == nil && ctx.Err() == nil {
				event, waitErr := conn.WaitForNotification(ctx)
				err = waitErr
				if err == nil && event.Payload == j.ID && !r.checkCancellation(ctx, j, cancel) {
					break
				}
			}
		}
		if conn != nil {
			closeCtx, done := context.WithTimeout(context.Background(), 2*time.Second)
			_ = conn.Close(closeCtx)
			done()
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(time.Second):
		}
	}
}

func (r repository) checkCancellation(ctx context.Context, j job, cancel context.CancelCauseFunc) bool {
	check, stop := context.WithTimeout(ctx, 2*time.Second)
	defer stop()
	requested, err := r.cancellationRequested(check, j)
	if requested {
		cancel(errCancelRequested)
	} else if errors.Is(err, errLost) {
		cancel(errLost)
	}
	return err == nil && !requested
}

func (r repository) reportCancellationStage(j job, stage string) {
	ctx, stop := context.WithTimeout(context.Background(), 2*time.Second)
	defer stop()
	_, err := r.db.Exec(ctx, `UPDATE material_exports e SET stage=$4,updated_at=now()
FROM generation_jobs j WHERE e.id=$1 AND e.generation_job_id=j.id AND e.user_id=$2
AND e.status='cancelling' AND e.deleted_at IS NULL AND j.worker_id=$3
AND j.phase='cancelling' AND j.status='running' AND j.lease_expires_at>now()`, j.Export, j.User, r.owner, stage)
	if err != nil {
		log.Printf("could not report cancellation stage %s: %v", j.ID, err)
	}
}

func (s storage) discardCancelledArchive(ctx context.Context, archive string) error {
	if archive == "" {
		return nil
	}
	address, err := url.Parse(archive)
	if err != nil {
		return err
	}
	return s.bucket.DeleteObject(strings.TrimPrefix(address.Path, "/"), oss.WithContext(ctx))
}
