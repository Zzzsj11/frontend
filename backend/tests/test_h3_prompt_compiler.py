from app.h3_prompt_compiler import detect_h3_mode, reference_bindings
from app.schemas import VideoGenerationCreate


def test_h3_detection_keeps_explicit_mode_and_identifies_references():
    assert detect_h3_mode(VideoGenerationCreate(prompt="原文")) == "text"
    assert detect_h3_mode(VideoGenerationCreate(prompt="原文", image_urls=["a.png"])) == "reference"
    assert detect_h3_mode(VideoGenerationCreate(prompt="原文", image_urls=["a.png"], h3_mode="first_frame")) == "first_frame"


def test_h3_reference_bindings_describe_inputs_without_editing_prompt():
    text = "  镜头原文。\n"
    payload = VideoGenerationCreate(prompt=text, image_urls=["a.png"], video_urls=["b.mp4"], audio_urls=["c.wav"], h3_audio_usage="reuse")
    assert reference_bindings(payload) == {
        "Picture 1": {"type": "image", "url": "a.png"},
        "Video 1": {"type": "video", "url": "b.mp4"},
        "Audio 1": {"type": "audio", "url": "c.wav", "usage": "reuse"},
    }
    assert payload.prompt == text
