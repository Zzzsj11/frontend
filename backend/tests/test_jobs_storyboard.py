from __future__ import annotations

import asyncio
import dataclasses

import pytest


def test_storyboard_deadlock_is_classified_for_clear_user_feedback() -> None:
    from app.storyboards import line_read
    from app.storyboards import status as storyboard_status

    error = RuntimeError("asyncpg.exceptions.DeadlockDetectedError: deadlock detected")
    assert storyboard_status._is_deadlock_error(error) is True
    assert line_read._storyboard_error_summary(str(error)) == "系统并发写入冲突，可重新生成"


def test_storyboard_line_failure_does_not_mark_outline_failed(monkeypatch) -> None:
    from app.jobs import Job
    from app.storyboards import execution as storyboard_execution

    async def fail_line(_job: Job) -> dict:
        raise RuntimeError("line failed")

    def forbidden_session():
        raise AssertionError("storyboard_line failure must not enter outline failure persistence")

    monkeypatch.setattr(storyboard_execution, "_run_storyboard_line_generation", fail_line)
    monkeypatch.setattr(storyboard_execution, "session_factory", forbidden_session)
    job = Job(
        id="job-line-failed",
        kind="storyboard_line",
        user_id="user-1",
        project_id="project-1",
        project_task_id="task-1",
        storyboard_line_id="line-1",
        request={},
    )

    with pytest.raises(RuntimeError, match="line failed"):
        asyncio.run(storyboard_execution.run_storyboard_job(job))


def test_storyboard_line_generation_has_twelve_minute_total_timeout(monkeypatch) -> None:
    from app.jobs import Job
    from app.storyboards import execution as storyboard_execution
    from app.storyboards import line_execution

    class Entity:
        deleted_at = None
        storyboard_type = "general_random"

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _model, _entity_id):
            return Entity()

    failure: dict[str, str] = {}

    async def never_returns(**_kwargs):
        await asyncio.Event().wait()

    async def persist_failure(_job, line_id, task_id, exc):
        failure.update(line_id=line_id, task_id=task_id, error=str(exc))

    monkeypatch.setattr(line_execution, "session_factory", Session)
    monkeypatch.setattr(line_execution, "generate_storyboard_line", never_returns)
    monkeypatch.setattr(line_execution, "_persist_storyboard_line_failure", persist_failure)
    monkeypatch.setattr(line_execution, "settings", dataclasses.replace(line_execution.settings, storyboard_line_timeout_seconds=0.01))
    job = Job(
        id="job-line-timeout",
        kind="storyboard_line",
        user_id="user-1",
        project_id="project-1",
        project_task_id="task-1",
        storyboard_line_id="line-1",
        request={"source": "general_random"},
    )

    with pytest.raises(TimeoutError, match="逐镜提示词生成超过1分钟"):
        asyncio.run(storyboard_execution.run_storyboard_job(job))
    assert failure == {
        "line_id": "line-1",
        "task_id": "task-1",
        "error": "逐镜提示词生成超过1分钟，已判定失败，请重新生成",
    }


def test_storyboard_status_refresh_retries_postgres_deadlock(monkeypatch) -> None:
    from sqlalchemy.exc import DBAPIError

    from app.storyboards import status as storyboard_status

    class Deadlock(Exception):
        sqlstate = "40P01"

    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

        def scalars(self):
            return self

        def all(self):
            return self.value

    task = type("Task", (), {"id": "task-1", "status": "generating"})()
    attempts = 0

    class Session:
        calls = 0

        async def __aenter__(self):
            nonlocal attempts
            attempts += 1
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _statement):
            self.calls += 1
            if attempts < 3:
                raise DBAPIError("select", {}, Deadlock(), False)
            return Result(task if self.calls == 1 else ["succeeded", "succeeded"])

        async def commit(self):
            return None

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(storyboard_status, "session_factory", Session)
    monkeypatch.setattr(storyboard_status.asyncio, "sleep", no_sleep)
    asyncio.run(storyboard_status._refresh_storyboard_status_for_task("task-1"))

    assert attempts == 3
    assert task.status == "ready"
