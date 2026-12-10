package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// main Go 可执行程序的入口。启动失败会以非零状态退出，便于容器判断进程失败。
func main() {
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

// run 装载配置并注册 worker。health 子命令只检查当前主机的数据库心跳。
func run() error {
	if len(os.Args) == 2 && os.Args[1] == "job" {
		ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
		defer cancel()
		return runJobPod(ctx)
	}
	if len(os.Args) == 2 && os.Args[1] == "node" {
		return runNode()
	}
	if err := loadSecrets(); err != nil {
		return err
	}
	host, err := os.Hostname()
	if err != nil {
		return err
	}
	opening, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	db, err := pgxpool.New(opening, databaseURL())
	if err != nil {
		return errors.New("invalid PostgreSQL configuration")
	}
	defer db.Close()
	if len(os.Args) == 2 && os.Args[1] == "health" {
		var healthy bool
		stale, err := number("WORKER_STALE_SECONDS", 180, 60, 86400)
		if err != nil {
			return err
		}
		err = db.QueryRow(opening, `SELECT EXISTS(SELECT 1 FROM worker_instances WHERE hostname=$1 AND status='running' AND deleted_at IS NULL
  AND kinds::jsonb @> '["export"]'::jsonb AND last_heartbeat_at>now()-make_interval(secs=>$2))`, host, stale).Scan(&healthy)
		if err != nil || !healthy {
			return errors.New("export worker heartbeat unavailable")
		}
		return nil
	}
	c, err := readConfig()
	if err != nil {
		return err
	}
	store, err := newStorage(c)
	if err != nil {
		return errors.New("unable to initialize OSS")
	}
	store.jobs, err = loadJobRunner(jobDir(), env("DEPLOYMENT_TIER", "test"))
	if err != nil {
		return err
	}
	if store.jobs != nil {
		defer store.jobs.close()
		store.bundleIO, err = newBundleIO()
		if err != nil {
			return err
		}
	} else {
		store.pool, err = loadNodePool()
		if err != nil {
			return err
		}
	}
	if slots := poolCapacity(store); slots > 0 {
		c.slots = slots
		c.workers = slots
	}
	var suffix [8]byte
	if _, err = rand.Read(suffix[:]); err != nil {
		return err
	}
	owner := fmt.Sprintf("worker-%s-%d-%s", host, os.Getpid(), hex.EncodeToString(suffix[:]))
	r := repository{db: db, owner: owner, leaseSeconds: int(c.lease.Seconds())}
	_, err = db.Exec(opening, `INSERT INTO worker_instances(id,hostname,pid,version,kinds,providers,status,active_job_count,started_at,last_heartbeat_at,created_at,updated_at)
 VALUES($1,$2,$3,$4,'["export"]','[]','running',0,now(),now(),now(),now())`, owner, host, os.Getpid(), env("RELEASE_VERSION", "development"))
	if err != nil {
		return fmt.Errorf("register export worker: %w", err)
	}
	stop, stopSignals := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer stopSignals()
	return serve(stop, r, store, c)
}

// workerStatus 更新实例心跳和运行状态。实例心跳与单个工单的续租相互独立。
func workerStatus(r repository, status string, active int) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_, err := r.db.Exec(ctx, `UPDATE worker_instances SET status=$2,active_job_count=$3,last_heartbeat_at=now(),updated_at=now(),
 draining_at=CASE WHEN $2::varchar='draining' THEN coalesce(draining_at,now()) ELSE draining_at END,
 stopped_at=CASE WHEN $2::varchar='stopped' THEN now() ELSE stopped_at END WHERE id=$1`, r.owner, status, active)
	if err != nil {
		log.Printf("could not update export worker heartbeat: %v", err)
	}
	return err
}

// serve 集中处理轮询、实例心跳、租约巡检和工单完成通知。active 由这一条协程维护。
func serve(stop context.Context, r repository, store storage, c config) error {
	poll := time.NewTicker(750 * time.Millisecond)
	defer poll.Stop()
	heartbeat := time.NewTicker(5 * time.Second)
	defer heartbeat.Stop()
	recoverTick := time.NewTicker(15 * time.Second)
	defer recoverTick.Stop()
	done := make(chan struct{}, c.workers)
	active := 0
	recoverJobs := func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := r.recover(ctx); err != nil {
			log.Printf("export recovery: %v", err)
		}
	}
	startJobs := func() {
		if active >= c.workers {
			return
		}
		ctx, cancel := context.WithTimeout(stop, 5*time.Second)
		defer cancel()
		batch, err := r.claim(ctx, c.slots, c.workers-active)
		if err != nil {
			if stop.Err() == nil {
				log.Printf("claim exports: %v", err)
			}
			return
		}
		active += len(batch)
		for _, j := range batch {
			go func() { defer func() { done <- struct{}{} }(); execute(r, store, c, j) }()
		}
	}
	recoverJobs()
	startJobs()
	for {
		select {
		// 停止领单后继续更新 draining 心跳，直到所有在途任务退出。
		case <-stop.Done():
			workerStatus(r, "draining", active)
			for active > 0 {
				select {
				case <-done:
					active--
				case <-heartbeat.C:
					workerStatus(r, "draining", active)
				}
			}
			workerStatus(r, "stopped", 0)
			return nil
		case <-done:
			active--
			startJobs()
		case <-poll.C:
			startJobs()
		case <-heartbeat.C:
			workerStatus(r, "running", active)
		case <-recoverTick.C:
			recoverJobs()
		}
	}
}

// execute 用独立于停机信号的上下文执行工单，使正常停机可以等待在途任务。确认失租时取消处理。
func execute(r repository, store storage, c config, j job) {
	ctx, stop := context.WithCancelCause(context.Background())
	watchDone := make(chan struct{})
	go func() {
		defer close(watchDone)
		r.watchCancellation(ctx, j, stop)
	}()
	heartbeatDone := make(chan struct{})
	defer func() {
		stop(nil)
		<-watchDone
		<-heartbeatDone
	}()
	go func() {
		defer close(heartbeatDone)
		ticker := time.NewTicker(min(30*time.Second, c.lease/3))
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				renewal, cancel := context.WithTimeout(ctx, 5*time.Second)
				err := r.renew(renewal, j)
				cancel()
				if errors.Is(err, errLost) {
					stop(errLost)
					return
				}
				if err != nil && ctx.Err() == nil {
					log.Printf("could not renew export %s", j.ID)
				}
			}
		}
	}()
	j.receipt = &archiveIdentity{}
	archive, size, err := process(ctx, r, store, c, j)
	failure := ""
	if err != nil && !errors.Is(context.Cause(ctx), errCancelRequested) && !errors.Is(err, errCancelRequested) {
		log.Printf("export %s: %v", j.ID, err)
		failure = "素材导出失败，请重试"
	}
	finished, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	err = r.finish(finished, j, archive, size, failure)
	cancel()
	if errors.Is(err, errCancelRequested) {
		if archive != "" {
			r.reportCancellationStage(j, "移除未交付的 ZIP")
		}
		cleanup, done := context.WithTimeout(context.Background(), 30*time.Second)
		if cleanupErr := store.discardCancelledArchive(cleanup, archive); cleanupErr != nil {
			log.Printf("could not delete cancelled archive %s: %v", j.ID, cleanupErr)
		}
		done()
		finishCancel, done := context.WithTimeout(context.Background(), 5*time.Second)
		err = r.finishCancellation(finishCancel, j)
		done()
	}
	if err != nil && !errors.Is(err, errLost) {
		log.Printf("could not publish export %s: %v", j.ID, err)
	}
}

// process 校验工单标识、组装素材清单并生成本次尝试独有的对象键。进度回调由 ZIP 写入器驱动。
func process(ctx context.Context, r repository, store storage, c config, j job) (string, int64, error) {
	for _, id := range []string{j.User, j.Task, j.Project, j.Export} {
		if id == "" || strings.ContainsAny(id, "/\\%") || id == "." || id == ".." {
			return "", 0, errors.New("invalid export identity")
		}
	}
	m, err := r.manifest(ctx, j)
	if err != nil {
		return "", 0, err
	}
	if m.readyURL != "" {
		return m.readyURL, m.readySize, nil
	}
	directory := "users/" + j.User + "/exports/" + j.Task
	if m.bundle {
		directory = "users/" + j.User + "/exports/projects/" + j.Project
	}
	var suffix [8]byte
	if _, err = rand.Read(suffix[:]); err != nil {
		return "", 0, err
	}
	key := fmt.Sprintf("%s/%s/%s-%d-%s.zip", c.prefix, directory, j.Export, j.Attempt, hex.EncodeToString(suffix[:]))
	if err = r.progress(ctx, j, 5, 0, len(m.sources), 0, 0, "正在整理视频脚本与素材"); err != nil {
		return "", 0, err
	}
	report := func(snapshot archiveSnapshot) error {
		percent, stage := snapshot.display(len(m.sources))
		return r.progress(ctx, j, percent, snapshot.count, len(m.sources), snapshot.read, snapshot.archiveSize, stage)
	}
	saveSize := func(item source, size int64) error {
		_, err := r.db.Exec(ctx, `UPDATE digital_humans SET avatar_file_size=$4,updated_at=now() WHERE id=$1 AND user_id=$2 AND avatar_url=$3
   AND scope='private' AND deleted_at IS NULL AND avatar_file_size IS NULL`, item.ID, j.User, item.URL, size)
		return err
	}
	m.receipt = j.receipt
	if m.bundle && store.jobs != nil {
		plan, err := store.planBundle(j.User, m.sources, c.limit)
		if err != nil {
			return "", 0, err
		}
		if plan != nil {
			return store.copyBundle(ctx, r, j, key, m, plan, report)
		}
	}
	if poolCapacity(store) > 0 && !m.bundle {
		return store.pooledArchive(ctx, key, m, c.limit, report, saveSize)
	}
	return store.buildArchive(ctx, key, m, c.limit, report, saveSize, func(stage string) {
		r.reportCancellationStage(j, stage)
	})
}
