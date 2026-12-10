package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// 用隔离 PostgreSQL 测试领单、续租与导出状态流转。
func TestPostgresExportLifecycle(t *testing.T) {
	if os.Getenv("GO_EXPORT_WORKER_DISPOSABLE_DB") != "1" {
		t.Skip("requires disposable PostgreSQL fixture")
	}
	ctx := context.Background()
	db, err := pgxpool.New(ctx, databaseURL())
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var name string
	if err = db.QueryRow(ctx, "SELECT current_database()").Scan(&name); err != nil || name != "mv_local_proof" {
		t.Fatalf("refusing non-disposable database: %v", err)
	}
	first := repository{db: db, owner: "first-worker", leaseSeconds: 60}
	second := repository{db: db, owner: "second-worker", leaseSeconds: 60}
	if _, err = db.Exec(ctx, `INSERT INTO worker_instances(id,hostname,pid,version,kinds,providers,status,active_job_count,started_at,last_heartbeat_at,created_at,updated_at)
 VALUES($1,'test-host',1,'test','["export"]','[]','running',0,now(),now()-interval '5 minutes',now(),now())`, first.owner); err != nil {
		t.Fatal(err)
	}
	if err = workerStatus(first, "draining", 1); err != nil {
		t.Fatal(err)
	}
	var heartbeatOK bool
	if err = db.QueryRow(ctx, `SELECT status='draining' AND active_job_count=1 AND draining_at IS NOT NULL
 AND last_heartbeat_at>now()-interval '5 seconds' FROM worker_instances WHERE id=$1`, first.owner).Scan(&heartbeatOK); err != nil || !heartbeatOK {
		t.Fatalf("worker heartbeat not persisted: %v", err)
	}
	if _, err = db.Exec(ctx, `UPDATE generation_jobs SET created_at=now()-interval '1 hour'
 WHERE id IN ('go-job-a','go-job-bundle')`); err != nil {
		t.Fatal(err)
	}
	if _, err = db.Exec(ctx, `UPDATE material_exports SET created_at=now()-interval '1 minute' WHERE id='go-export-bundle'`); err != nil {
		t.Fatal(err)
	}
	firstClaim, err := first.claim(ctx, 5, 1)
	if err != nil || len(firstClaim) != 1 || firstClaim[0].Task != "go-task-bundle" {
		t.Fatalf("claim should prefer earlier export within a batch: %v: %v", firstClaim, err)
	}
	bundle := firstClaim[0]
	jobs, err := first.claim(ctx, 5, 5)
	if err != nil || len(jobs) != 1 || jobs[0].Task != "go-task-a" {
		t.Fatalf("remaining claim %v: %v", jobs, err)
	}
	if next, err := second.claim(ctx, 5, 5); err != nil || len(next) != 0 {
		t.Fatalf("switched projects while first is active: %v %v", next, err)
	}
	j := jobs[0]
	data, err := os.ReadFile(os.Getenv("GO_EXPORT_WORKER_MANIFEST"))
	if err != nil {
		t.Fatalf("read Python inline manifest from disposable proof: %v", err)
	}
	var expected struct {
		Sources  []source
		Markdown string
	}
	if err := json.Unmarshal(data, &expected); err != nil {
		t.Fatal(err)
	}
	m, err := first.manifest(ctx, j)
	if err != nil || !reflect.DeepEqual(m.sources, expected.Sources) || m.markdown != expected.Markdown {
		t.Fatalf("bad manifest: %+v %v", m, err)
	}
	bm, err := first.manifest(ctx, bundle)
	if err != nil || !bm.bundle || len(bm.sources) != 1 || bm.sources[0].Name != "member.zip" {
		t.Fatalf("bad bundle: %+v %v", bm, err)
	}
	if err = first.progress(ctx, j, 5, 1, 1, 1234, 0, "正在打包"); err != nil {
		t.Fatal(err)
	}
	if err = second.finish(ctx, j, "https://failure.invalid", 1234, ""); !errors.Is(err, errLost) {
		t.Fatalf("stale owner write: %v", err)
	}
	if err = first.renew(ctx, j); err != nil {
		t.Fatal(err)
	}
	if err = first.finish(ctx, j, "https://some.example/asset.zip", 1234, ""); err != nil {
		t.Fatal(err)
	}
	if _, err = db.Exec(ctx, "UPDATE generation_jobs SET lease_expires_at=now()-interval '1 second' WHERE id=$1", bundle.ID); err != nil {
		t.Fatal(err)
	}
	if err = second.recover(ctx); err != nil {
		t.Fatal(err)
	}
	next, err := second.claim(ctx, 5, 5)
	if err != nil || len(next) != 1 || next[0].ID != bundle.ID || next[0].Attempt != 2 {
		t.Fatalf("replay %v %v", next, err)
	}
	replayed := next[0]
	tx, err := db.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer tx.Rollback(ctx)
	if _, err = tx.Exec(ctx, "UPDATE generation_jobs SET phase='cancelling' WHERE id=$1", replayed.ID); err != nil {
		t.Fatal(err)
	}
	if _, err = tx.Exec(ctx, "UPDATE material_exports SET status='cancelling' WHERE id=$1", replayed.Export); err != nil {
		t.Fatal(err)
	}
	watchCtx, cancel := context.WithCancelCause(ctx)
	watcher := make(chan struct{})
	go func() {
		defer close(watcher)
		second.watchCancellation(watchCtx, replayed, cancel)
	}()
	defer func() { cancel(nil); <-watcher }()
	if _, err = tx.Exec(ctx, "SELECT pg_notify('material_export_cancel',$1)", replayed.ID); err != nil {
		t.Fatal(err)
	}
	if err = tx.Commit(ctx); err != nil {
		t.Fatal(err)
	}
	select {
	case <-watchCtx.Done():
		if !errors.Is(context.Cause(watchCtx), errCancelRequested) {
			t.Fatal(context.Cause(watchCtx))
		}
	case <-time.After(4 * time.Second):
		t.Fatal("worker missed cancellation")
	}
	second.reportCancellationStage(replayed, "清理 OSS 上传分片")
	var stage string
	if err = db.QueryRow(ctx, "SELECT stage FROM material_exports WHERE id=$1", replayed.Export).Scan(&stage); err != nil || stage != "清理 OSS 上传分片" {
		t.Fatalf("cancellation stage not published: %q %v", stage, err)
	}
	if err = second.finish(ctx, replayed, "https://some.example/cancelled.zip", 1234, ""); !errors.Is(err, errCancelRequested) {
		t.Fatalf("published archive after cancellation: %v", err)
	}
	if err = second.finishCancellation(ctx, replayed); err != nil {
		t.Fatal(err)
	}
	next, err = first.claim(ctx, 5, 5)
	if err != nil || len(next) != 1 || next[0].Project != "go-project-b" {
		t.Fatalf("next project %v %v", next, err)
	}
	if err = first.finish(ctx, next[0], "https://some.example/next.zip", 1234, ""); err != nil {
		t.Fatal(err)
	}
	var cancelled bool
	if err = db.QueryRow(ctx, `SELECT j.status='cancelled' AND e.status='cancelled' AND e.archive_url IS NULL
FROM generation_jobs j JOIN material_exports e ON e.generation_job_id=j.id WHERE j.id=$1`, replayed.ID).Scan(&cancelled); err != nil || !cancelled {
		t.Fatalf("cancellation was not terminal on both records: %v", err)
	}
	var jobStatus, exportStatus string
	if err = db.QueryRow(ctx, `SELECT j.status,e.status FROM generation_jobs j JOIN material_exports e ON e.generation_job_id=j.id WHERE j.id=$1`, j.ID).Scan(&jobStatus, &exportStatus); err != nil || jobStatus != "succeeded" || exportStatus != "ready" {
		t.Fatalf("unexpected publication: %s %s %v", jobStatus, exportStatus, err)
	}
}
