from types import SimpleNamespace

import pytest

from app.schemas import VideoGenerationCreate
from app.video_requests import compile_video_snapshot


@pytest.mark.parametrize("h3", [False, True])
def test_video_snapshot_preserves_prompt_and_h3_controls(h3):
    text = "  音乐属性：红歌 / 军营。\n发型不变。\n"
    payload = VideoGenerationCreate(prompt=text, generate_audio=False)
    model = SimpleNamespace(code="test", modality="video", provider_model_id="test", capabilities={"h3Modes": ["text"]} if h3 else {})
    original = payload.model_dump()
    provider = SimpleNamespace(code="all-in-one")
    snapshot = compile_video_snapshot(payload, model, provider, original_input=original, submission_input=original, identity_indices=set())
    assert snapshot["prompt"] == payload.prompt == text
    assert snapshot["_originalSubmissionInput"]["prompt"] == text
    assert snapshot["_submissionInput"]["prompt"] == text
    assert snapshot.get("_h3Mode") == ("text" if h3 else None)
    assert "_allowContentSafetyRetry" not in snapshot
