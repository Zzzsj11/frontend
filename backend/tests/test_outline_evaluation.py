import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.database import session_factory
from app.models import GenerationJobModel, LlmCallLogModel, TokenUsageModel
from scripts import evaluate_outline_model


@pytest.mark.parametrize("success", [True, False])
async def test_evaluation_job_logs_and_usage_share_agent_run(client, monkeypatch, success):
    run_id = "evaluation-test-" + uuid4().hex
    source_id = "source-" + run_id
    owner = client.get("/api/auth/me").json()
    payload = {"counts": {"total": 1, "empty": 1, "character": 0}, "characters": []}
    async with session_factory.begin() as db:
        db.add(GenerationJobModel(id=source_id, kind="general_outline", user_id=owner["id"]))
        await db.flush()
        db.add(
            LlmCallLogModel(
                id="log-" + source_id,
                generation_job_id=source_id,
                operation="general_story_outline_v2",
                provider="mock",
                model="mock",
                request_messages=[{"role": "system", "content": "synthetic"}, {"role": "user", "content": json.dumps(payload)}],
            )
        )

    fake_sdk = MagicMock()
    shot = {"i": 0, "t": "e", "s": "海岸", "b": "建立", "c": [], "a": "浪花", "e": "平静", "m": "广角"}
    response = SimpleNamespace(
        id="mock-response",
        usage=SimpleNamespace(model_dump=lambda **_: {"total_tokens": 12}),
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"shots": [shot]})), finish_reason="stop")],
    )
    fake_sdk.return_value.__aenter__.return_value.chat.completions.create = AsyncMock(return_value=response, side_effect=None if success else RuntimeError("synthetic failure"))
    monkeypatch.setattr(evaluate_outline_model, "AsyncOpenAI", fake_sdk)
    args = SimpleNamespace(run_id=run_id, source_job=source_id, owner=owner["username"], model="mock", repair_job=None, enforce_contract=False)
    await evaluate_outline_model.run(args)
    assert fake_sdk.call_args.kwargs["default_headers"] == {"X-Agent-Run-Id": run_id, "X-Agent-Name": "code-agent", "X-Test-Run-Id": run_id}

    async with session_factory() as db:
        job = (await db.scalars(select(GenerationJobModel).where(GenerationJobModel.agent_run_id == run_id))).one()
        assert job.status == ("succeeded" if success else "failed")
        usage = (await db.scalars(select(TokenUsageModel).where(TokenUsageModel.generation_job_id == job.id))).one()
        log = (await db.scalars(select(LlmCallLogModel).where(LlmCallLogModel.generation_job_id == job.id))).one()
        for row in (job, log, usage):
            assert (row.generation_origin, row.agent_name, row.agent_run_id, row.test_run_id) == ("agent_test", "code-agent", run_id, run_id)
        assert usage.total_tokens == (12 if success else 0)
    query = {"origin": "agent_test", "agentRunId": run_id}
    records = client.get("/api/admin/llm-calls", params=query).json()
    assert records["total"] == 1
    assert records["items"][0]["generationJobId"] == job.id
    assert client.get("/api/admin/llm-calls", params={**query, "origin": "business"}).json()["total"] == 0
