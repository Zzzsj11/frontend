package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"path"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

type job struct {
	ID, Export, User, Project, Task string
	Attempt                         int
	receipt                         *archiveIdentity
}
type repository struct {
	db           *pgxpool.Pool
	owner        string
	leaseSeconds int
}

var errLost = errors.New("export lease lost")
var errCancelRequested = errors.New("export cancellation requested")

// claim 在事务级锁内统计运行工单并领取排队工单。提交后由 running 记录占用全局槽位。
func (r repository) claim(ctx context.Context, capacity, free int) ([]job, error) {
	tx, err := r.db.Begin(ctx)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback(ctx)
	if _, err = tx.Exec(ctx, `SELECT pg_advisory_xact_lock(hashtextextended('mv:export:render',0))`); err != nil {
		return nil, err
	}
	// 全局槽位由数据库里的 running 行表示，事务锁只保护领单过程。
	var used int
	if err = tx.QueryRow(ctx, `SELECT count(*) FROM generation_jobs WHERE kind='export' AND status='running' AND deleted_at IS NULL`).Scan(&used); err != nil {
		return nil, err
	}
	if capacity <= used {
		return nil, nil
	}
	rows, err := tx.Query(ctx, `
 WITH leader AS (
  SELECT project_id FROM generation_jobs WHERE kind='export' AND deleted_at IS NULL AND status IN ('queued','running')
  ORDER BY (status='running') DESC,created_at,id LIMIT 1
 ), next AS (
  SELECT j.id FROM generation_jobs j CROSS JOIN leader l
  LEFT JOIN material_exports e ON e.id=j.request->>'export_id' AND e.generation_job_id=j.id
  WHERE j.kind='export' AND j.status='queued' AND j.deleted_at IS NULL
   AND (j.project_id IS NOT DISTINCT FROM l.project_id OR e.export_kind='project_materials')
  ORDER BY j.created_at,e.created_at NULLS LAST,j.id LIMIT $1 FOR UPDATE OF j SKIP LOCKED
 )
 UPDATE generation_jobs j SET status='running',phase='executing',worker_id=$2,claimed_at=now(),started_at=coalesce(started_at,now()),
 heartbeat_at=now(),lease_expires_at=now()+make_interval(secs=>$3),updated_at=now()
 FROM next WHERE j.id=next.id
 RETURNING j.id,coalesce(j.request->>'export_id',''),coalesce(j.user_id,''),coalesce(j.project_id,''),coalesce(j.project_task_id,''),j.attempt`, min(capacity-used, free), r.owner, r.leaseSeconds)
	if err != nil {
		return nil, err
	}
	batch, err := pgx.CollectRows(rows, func(row pgx.CollectableRow) (job, error) {
		var j job
		err := row.Scan(&j.ID, &j.Export, &j.User, &j.Project, &j.Task, &j.Attempt)
		return j, err
	})
	if err != nil {
		return nil, err
	}
	return batch, tx.Commit(ctx)
}

// recover 只扫描已过期的运行工单。按是否已有归档和尝试次数决定补齐成功、重新排队或标记失败。
func (r repository) recover(ctx context.Context) error {
	_, err := r.db.Exec(ctx, `
 WITH stale AS (
  SELECT j.id,j.attempt,j.phase,e.status='ready' AND e.deleted_at IS NULL AS ready,e.id AS export_id,e.archive_url,e.archive_size,e.finished_at
  FROM generation_jobs j LEFT JOIN material_exports e ON e.generation_job_id=j.id AND e.id=j.request->>'export_id' AND e.user_id=j.user_id
  WHERE j.kind='export' AND j.status='running' AND j.deleted_at IS NULL
  AND coalesce(j.lease_expires_at,j.updated_at+make_interval(secs=>$1)) < now()
  LIMIT 1000 FOR UPDATE OF j SKIP LOCKED
 ), jobs AS (
  UPDATE generation_jobs j SET
  status=CASE WHEN s.phase='cancelling' THEN 'cancelled' WHEN s.ready THEN 'succeeded' WHEN s.attempt<3 THEN 'queued' ELSE 'failed' END,
  phase=CASE WHEN s.phase='cancelling' THEN 'cancelled' WHEN s.ready THEN 'succeeded' WHEN s.attempt<3 THEN 'queued' ELSE 'failed' END,
  progress=CASE WHEN s.ready THEN 100 ELSE j.progress END,
  attempt=CASE WHEN s.phase<>'cancelling' AND NOT coalesce(s.ready,false) AND s.attempt<3 THEN s.attempt+1 ELSE s.attempt END,
  result=CASE WHEN s.ready THEN json_build_object('exportId',s.export_id,'archiveUrl',s.archive_url,'archiveSize',s.archive_size) ELSE j.result END,
  error=CASE WHEN s.phase<>'cancelling' AND NOT coalesce(s.ready,false) AND s.attempt>=3 THEN 'Worker中断且重试次数已耗尽，请重新提交' ELSE NULL END,
  started_at=CASE WHEN NOT coalesce(s.ready,false) AND s.attempt<3 THEN NULL ELSE j.started_at END,
  finished_at=CASE WHEN s.phase='cancelling' THEN now() WHEN s.ready THEN coalesce(s.finished_at,now()) WHEN s.attempt>=3 THEN now() ELSE NULL END,
  worker_id=NULL, heartbeat_at=NULL,lease_expires_at=NULL,updated_at=now()
  FROM stale s WHERE j.id=s.id RETURNING j.id,j.status,j.error,s.export_id
 )
 UPDATE material_exports e SET status=jobs.status,
 stage=CASE WHEN jobs.status='cancelled' THEN '已取消' WHEN jobs.status='queued' THEN '任务中断，正在自动恢复' ELSE '导出中断，请重试' END,
 error=jobs.error,finished_at=CASE WHEN jobs.status IN ('failed','cancelled') THEN now() ELSE NULL END,updated_at=now()
 FROM jobs WHERE e.id=jobs.export_id AND e.status IN ('queued','running','cancelling') AND e.deleted_at IS NULL AND jobs.status IN ('queued','failed','cancelled')`, r.leaseSeconds)
	return err
}

// renew 只允许当前 owner 给尚未过期的租约续期。零行更新表示执行权已经丢失。
func (r repository) renew(ctx context.Context, j job) error {
	tag, err := r.db.Exec(ctx, `UPDATE generation_jobs SET heartbeat_at=now(),lease_expires_at=now()+make_interval(secs=>$3),updated_at=now()
 WHERE id=$1 AND worker_id=$2 AND status='running' AND deleted_at IS NULL AND lease_expires_at>now()`, j.ID, r.owner, r.leaseSeconds)
	if err == nil && tag.RowsAffected() != 1 {
		return errLost
	}
	return err
}

func (r repository) cancellationRequested(ctx context.Context, j job) (bool, error) {
	var requested bool
	err := r.db.QueryRow(ctx, `SELECT phase='cancelling' FROM generation_jobs WHERE id=$1 AND worker_id=$2 AND status='running'`, j.ID, r.owner).Scan(&requested)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, errLost
	}
	return requested, err
}

func (r repository) finishCancellation(ctx context.Context, j job) error {
	return r.locked(ctx, j, func(tx pgx.Tx) error {
		tag, err := tx.Exec(ctx, `UPDATE generation_jobs SET status='cancelled',phase='cancelled',error=NULL,
finished_at=now(),updated_at=now(),worker_id=NULL,heartbeat_at=NULL,lease_expires_at=NULL
WHERE id=$1 AND phase='cancelling'`, j.ID)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errLost
		}
		_, err = tx.Exec(ctx, `UPDATE material_exports SET status='cancelled',stage='已取消',error=NULL,
archive_url=NULL,archive_size=NULL,finished_at=now(),updated_at=now()
WHERE id=$1 AND generation_job_id=$2 AND user_id=$3 AND status='cancelling' AND deleted_at IS NULL`, j.Export, j.ID, j.User)
		return err
	})
}

func ensureNotCancelling(ctx context.Context, tx pgx.Tx, jobID string) error {
	var cancelling bool
	if err := tx.QueryRow(ctx, `SELECT phase='cancelling' FROM generation_jobs WHERE id=$1`, jobID).Scan(&cancelling); err != nil {
		return err
	}
	if cancelling {
		return errCancelRequested
	}
	return nil
}

// Always lock the job before its export, matching stale recovery.
func (r repository) locked(ctx context.Context, j job, action func(pgx.Tx) error) error {
	tx, err := r.db.Begin(ctx)
	if err != nil {
		return err
	}
	defer tx.Rollback(ctx)
	var id string
	err = tx.QueryRow(ctx, `SELECT id FROM generation_jobs WHERE id=$1 AND worker_id=$2 AND status='running' AND deleted_at IS NULL AND lease_expires_at>now() FOR UPDATE`, j.ID, r.owner).Scan(&id)
	if errors.Is(err, pgx.ErrNoRows) {
		return errLost
	}
	if err != nil {
		return err
	}
	if err = action(tx); err != nil {
		return err
	}
	return tx.Commit(ctx)
}

// progress 在当前租约保护下同步两张表。GREATEST 保持已保存的进度和计数单调增长。
func (r repository) progress(ctx context.Context, j job, percent, count, total int, bytes, size int64, stage string) error {
	return r.locked(ctx, j, func(tx pgx.Tx) error {
		tag, err := tx.Exec(ctx, `UPDATE material_exports SET status='running',progress=greatest(progress,$4),stage=$5,
  started_at=coalesce(started_at,now()),updated_at=now(),processed_assets=greatest(processed_assets,$6),total_assets=$7,
  processed_bytes=greatest(processed_bytes,$8),archive_size=CASE WHEN $9::bigint>0 THEN greatest(archive_size,$9) ELSE archive_size END,
  total_bytes=CASE WHEN $9>0 THEN greatest(total_bytes,$8) ELSE total_bytes END
  WHERE id=$1 AND generation_job_id=$2 AND user_id=$3 AND deleted_at IS NULL AND status IN ('queued','running')`,
			j.Export, j.ID, j.User, percent, stage, count, total, bytes, size)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			if err := ensureNotCancelling(ctx, tx, j.ID); err != nil {
				return err
			}
			return errors.New("export unavailable")
		}
		_, err = tx.Exec(ctx, `UPDATE generation_jobs SET progress=greatest(progress,$2),updated_at=now() WHERE id=$1`, j.ID, percent)
		return err
	})
}

// finish 在同一个事务内写入导出结果与工单终态，防止页面和队列看到相互矛盾的状态。
func (r repository) finish(ctx context.Context, j job, archive string, size int64, failure string) error {
	return r.locked(ctx, j, func(tx pgx.Tx) error {
		if err := ensureNotCancelling(ctx, tx, j.ID); err != nil {
			return err
		}
		if failure != "" {
			if _, err := tx.Exec(ctx, `UPDATE material_exports SET status='failed',stage='导出失败',error=$4,finished_at=now(),updated_at=now()
   WHERE id=$1 AND generation_job_id=$2 AND user_id=$3 AND deleted_at IS NULL AND status IN ('queued','running')`, j.Export, j.ID, j.User, failure); err != nil {
				return err
			}
			_, err := tx.Exec(ctx, `UPDATE generation_jobs SET status='failed',phase='failed',error=$2,finished_at=now(),updated_at=now(),worker_id=NULL,heartbeat_at=NULL,lease_expires_at=NULL WHERE id=$1`, j.ID, failure)
			return err
		}
		metadata := map[string]any{}
		if j.receipt != nil && j.receipt.ETag != "" {
			metadata["archiveIdentity"] = j.receipt
		}
		tag, err := tx.Exec(ctx, `UPDATE material_exports SET status='ready',stage='导出完成',progress=100,archive_url=$4,archive_size=$5,result_metadata=(coalesce(result_metadata::jsonb,'{}'::jsonb) || $6::jsonb)::json,finished_at=now(),updated_at=now(),error=NULL
  WHERE id=$1 AND generation_job_id=$2 AND user_id=$3 AND deleted_at IS NULL AND status IN ('queued','running','ready')`, j.Export, j.ID, j.User, archive, size, metadata)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errors.New("export unavailable")
		}
		if _, err = tx.Exec(ctx, `UPDATE material_exports old SET deleted_at=now(),updated_at=now()
FROM material_exports current WHERE current.id=$1 AND old.id<>current.id AND old.user_id=current.user_id
AND old.project_task_id=current.project_task_id AND old.export_kind=current.export_kind
AND old.status='ready' AND old.deleted_at IS NULL`, j.Export); err != nil {
			return err
		}

		_, err = tx.Exec(ctx, `UPDATE generation_jobs SET status='succeeded',phase='succeeded',progress=100,result=json_build_object('exportId',$2::text,'archiveUrl',$3::text,'archiveSize',$4::bigint),
  error=NULL,finished_at=now(),updated_at=now(),worker_id=NULL,heartbeat_at=NULL,lease_expires_at=NULL WHERE id=$1`, j.ID, j.Export, archive, size)
		return err
	})
}

type source struct {
	URL      string `json:"url"`
	Name     string `json:"arcname"`
	Bytes    int64  `json:"bytes"`
	ID       string
	Label    string
	Code     string
	Scope    string
	Identity *archiveIdentity `json:"archiveIdentity,omitempty"`
}
type manifest struct {
	receipt    *archiveIdentity
	checkpoint copyCheckpoint
	sources    []source
	markdown   string
	bundle     bool
	readyURL   string
	readySize  int64
}

// manifest 用可重复读快照检查所有权和导出状态。子项目读当前分镜及人物，主项目汇总读已保存的成员清单。
func (r repository) manifest(ctx context.Context, j job) (manifest, error) {
	tx, err := r.db.BeginTx(ctx, pgx.TxOptions{IsoLevel: pgx.RepeatableRead, AccessMode: pgx.ReadOnly})
	if err != nil {
		return manifest{}, err
	}
	defer tx.Rollback(ctx)
	var m manifest
	var kind, status, title, project, prompt string
	var snapshot []byte
	err = tx.QueryRow(ctx, `SELECT e.export_kind,e.status,coalesce(e.archive_url,''),coalesce(e.archive_size,0),e.input_snapshot,p.name,t.title,coalesce(t.overall_prompt,'')
 FROM material_exports e JOIN project_tasks t ON t.id=e.project_task_id JOIN projects p ON p.id=t.project_id
 WHERE e.id=$1 AND e.generation_job_id=$2 AND e.user_id=$3 AND p.user_id=$3 AND p.id=$4 AND t.id=$5
 AND e.deleted_at IS NULL AND t.deleted_at IS NULL AND p.deleted_at IS NULL`, j.Export, j.ID, j.User, j.Project, j.Task).
		Scan(&kind, &status, &m.readyURL, &m.readySize, &snapshot, &project, &title, &prompt)
	if err != nil {
		return m, err
	}
	if status == "ready" && m.readyURL != "" {
		return m, nil
	}
	if kind == "project_materials" {
		var data struct {
			Members    []source
			Checkpoint copyCheckpoint `json:"_ossCopy"`
		}
		if err := json.Unmarshal(snapshot, &data); err != nil {
			return m, err
		}
		if len(data.Members) == 0 {
			return m, errors.New("empty project bundle")
		}
		m.sources, m.bundle, m.checkpoint = data.Members, true, data.Checkpoint
		return m, nil
	}
	if kind != "materials" {
		return m, errors.New("unsupported export type")
	}
	if prompt == "" {
		prompt = "（未填写）"
	}
	var md strings.Builder
	fmt.Fprintf(&md, "# %s · %s\n\n## 整体提示词\n\n%s\n\n## 分镜提示词\n\n", project, title, prompt)
	rows, err := tx.Query(ctx, `SELECT coalesce(nullif(l.lyrics,''),nullif(l.shot_type,''),'分镜'),l.scene_prompt,l.shot_prompt,
 coalesce(a.video_url,''),coalesce(a.file_size,0)
 FROM storyboard_lines l LEFT JOIN LATERAL (
 SELECT video_url,file_size FROM shot_assets WHERE storyboard_line_id=l.id AND deleted_at IS NULL AND video_url<>''
 ORDER BY is_current DESC,created_at DESC,id DESC LIMIT 1
 ) a ON true WHERE l.project_task_id=$1 AND l.deleted_at IS NULL ORDER BY l.sort_order,l.id`, j.Task)
	if err != nil {
		return m, err
	}
	index := 0
	for rows.Next() {
		index++
		var heading, scene, shot string
		var s source
		if err = rows.Scan(&heading, &scene, &shot, &s.URL, &s.Bytes); err != nil {
			rows.Close()
			return m, err
		}
		fmt.Fprintf(&md, "### %02d. %s\n\n- 场景：%s\n- 镜头：%s\n\n", index, heading, scene, shot)
		if s.URL != "" {
			s.Name = fmt.Sprintf("videos/%02d.mp4", index)
			m.sources = append(m.sources, s)
		}
	}
	if err = rows.Err(); err != nil {
		return m, err
	}
	rows, err = tx.Query(ctx, `WITH refs AS (
 SELECT digital_human_id,0 AS tier,sort_order,id FROM project_cast WHERE project_task_id=$1 AND deleted_at IS NULL
 UNION ALL
 SELECT c.digital_human_id,1,c.sort_order,c.id FROM storyboard_line_cast c JOIN storyboard_lines l ON l.id=c.storyboard_line_id
 WHERE l.project_task_id=$1 AND l.deleted_at IS NULL AND c.deleted_at IS NULL
 ), unique_refs AS (
 SELECT DISTINCT ON (digital_human_id) * FROM refs ORDER BY digital_human_id,tier,sort_order,id
 )
 SELECT h.id,h.name,coalesce(nullif(h.asset_code,''),h.id),h.avatar_url,coalesce(h.avatar_file_size,0),h.scope
 FROM unique_refs r JOIN digital_humans h ON h.id=r.digital_human_id
 WHERE h.deleted_at IS NULL AND (h.scope='system' OR h.user_id=$2) AND h.avatar_url<>''
 ORDER BY r.tier,r.sort_order,r.id`, j.Task, j.User)
	if err != nil {
		return m, err
	}
	index = 0
	for rows.Next() {
		index++
		var s source
		if err = rows.Scan(&s.ID, &s.Label, &s.Code, &s.URL, &s.Bytes, &s.Scope); err != nil {
			rows.Close()
			return m, err
		}
		u, err := url.Parse(s.URL)
		if err != nil {
			rows.Close()
			return m, err
		}
		suffix := strings.ToLower(path.Ext(u.Path))
		switch suffix {
		case ".jpg", ".jpeg", ".png", ".webp":
		default:
			suffix = ".jpg"
		}
		s.Name = fmt.Sprintf("characters/%02d-%s%s", index, s.Code, suffix)
		if index == 1 {
			md.WriteString("## 人物素材\n\n")
		}
		fmt.Fprintf(&md, "- %s：\x60%s\x60\n\n", s.Label, s.Name)
		m.sources = append(m.sources, s)
	}
	if err = rows.Err(); err != nil {
		return m, err
	}
	m.markdown = strings.TrimSuffix(md.String(), "\n")
	return m, tx.Commit(ctx)
}
