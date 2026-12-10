from unittest.mock import AsyncMock, patch

import pytest


def test_line_edits_return_saved_cast_and_append_after_deletion(client):
    project = client.post("/api/projects", json={"name": "镜头排序回归"}).json()
    task = client.post(f"/api/projects/{project['id']}/tasks", json={}).json()
    endpoint = f"/api/tasks/{task['id']}"
    humans = [row["id"] for row in client.get("/api/digital-humans").json() if row["readOnly"]][:2]
    assert len(humans) == 2

    def append(lyrics):
        result = client.post(endpoint + "/storyboard/lines", json={"lyrics": lyrics, "digital_human_ids": humans[:1]})
        assert result.status_code == 201
        return result.json()["id"]

    first, middle, last = (append(name) for name in ("A", "B", "C"))
    for payload, expected in (({"lyrics": "改词"}, humans[:1]), ({"digital_human_ids": []}, []), ({"digital_human_ids": humans[1:]}, humans[1:])):
        result = client.patch(f"/api/storyboard-lines/{first}", json=payload)
        assert result.status_code == 200
        assert result.json()["digitalHumanIds"] == expected
        assert client.get(endpoint + f"/storyboard-lines/{first}").json()["digitalHumanIds"] == expected
    assert client.delete(f"/api/storyboard-lines/{middle}").status_code == 200
    appended = [append("D"), append("E")]
    import sqlite3

    from conftest import TEST_DB

    with sqlite3.connect(TEST_DB) as connection:
        positions = connection.execute("SELECT id,sort_order FROM storyboard_lines WHERE project_task_id=? AND deleted_at IS NULL ORDER BY sort_order,id", (task["id"],)).fetchall()
    assert positions == list(zip([first, last, *appended], [0, 2, 3, 4], strict=True))
    assert [row["id"] for row in client.get(endpoint).json()["lines"]] == [first, last, *appended]


@pytest.mark.parametrize("filename", ["wrong.wav", "broken.mp3"])
def test_invalid_optional_audio_never_writes_ass(client, filename):
    from fastapi import HTTPException
    from test_user_journey import ASS_CONTENT

    from app.api import ass_import as ass_import_api

    project = client.post("/api/projects", json={"name": "字幕校验回归"}).json()
    storage = AsyncMock()
    with (
        patch.object(ass_import_api, "get_storage", return_value=storage),
        patch.object(ass_import_api, "probe_audio_duration", AsyncMock(side_effect=HTTPException(422, "无效音频"))),
    ):
        result = client.post(
            "/api/storyboards/ass",
            data={"project_id": project["id"], "song_id": "10012204"},
            files={"ass_file": ("10012204-regression.ass", ASS_CONTENT, "text/plain"), "audio_file": (filename, b"broken", "audio/mpeg")},
        )
    assert result.status_code == 422
    storage.put_bytes.assert_not_awaited()


def test_small_sample_request_latency_matches_browser_nearest_rank(client):
    import asyncio
    from uuid import uuid4

    from app.database import session_factory
    from app.models import ApiRequestLogModel

    path = "/api/review-percentile-" + uuid4().hex

    async def seed():
        async with session_factory() as db:
            for ms in (10, 20, 1000):
                db.add(ApiRequestLogModel(id=uuid4().hex, path=path, method="GET", status_code=200, duration_ms=ms, run_id=""))
            await db.commit()

    asyncio.run(seed())
    rows = client.get("/api/admin/request-logs/summary", params={"hours": 1, "minCount": 3, "limit": 100}).json()
    assert next(row for row in rows if row["path"] == path)["p95Ms"] == 1000


def test_creative_upload_rejects_long_audio_before_writing(client):
    import io
    import wave

    from app import creative

    wav = io.BytesIO()
    with wave.open(wav, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(bytes(2 * 8000 * 16))
    with patch.object(creative, "get_storage", side_effect=AssertionError("unexpected write")):
        response = client.post("/api/creative/upload", files={"file": ("long.wav", wav.getvalue(), "audio/wav")})
    assert response.status_code == 422 and "15 秒" in response.json()["detail"]
