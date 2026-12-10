import asyncio
import io
import shutil
import subprocess
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import material_zip


@pytest.fixture(scope="module")
def streamzip_binary(tmp_path_factory):
    go = shutil.which("go")
    if not go:
        pytest.skip("Go is required for the streamzip protocol integration test")
    helper = tmp_path_factory.mktemp("streamzip") / "streamzip"
    subprocess.run([go, "build", "-o", str(helper), str(Path(__file__).resolve().parents[1] / "tools/streamzip/main.go")], check=True)
    return str(helper)


@pytest.mark.asyncio
@pytest.mark.parametrize(("source_kib", "known_kib", "expected_signatures"), [(4, 0, 10), (29, 0, 32), (4, 4, 5), (29, 29, 30), (29, 4, 32)])
async def test_go_helper_refills_only_when_needed(monkeypatch, streamzip_binary, source_kib, known_kib, expected_signatures):
    video = b"v" * (source_kib * 1024)
    uploaded = {}
    signed = []

    async def serve(reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).decode().splitlines()
            method, path, _ = headers[0].split()
            body = video
            if method == "PUT":
                length = next(int(h.split(":")[1]) for h in headers if h.lower().startswith("content-length:"))
                uploaded[int(path[1:])] = await reader.readexactly(length)
                body = b""
            writer.write(f'HTTP/1.1 200 OK\r\nConnection: close\r\nETag: "tag"\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"

        def sign(method, key, ttl, params, slash_safe):
            signed.append(int(params["partNumber"]))
            return f"{base}/{signed[-1]}"

        monkeypatch.setattr(material_zip, "HELPER", streamzip_binary)
        monkeypatch.setattr(material_zip, "PART_BYTES", 1024)
        monkeypatch.setattr(material_zip, "ESTIMATED_SOURCE_BYTES", 1024)
        sources = [{"URL": f"{base}/video", "Name": "video.mp4", "Bytes": known_kib * 1024}]
        parts, size, downloaded = await asyncio.wait_for(material_zip._run_helper(SimpleNamespace(sign_url=sign), "key", "id", sources, "md", 32 * 1024, AsyncMock()), 10)
    assert signed == list(range(1, expected_signatures + 1))
    assert [part.part_number for part in parts] == sorted(uploaded) == list(range(1, (size + 1023) // 1024 + 1))
    assert downloaded == len(video)
    with zipfile.ZipFile(io.BytesIO(b"".join(uploaded[p.part_number] for p in parts))) as archive:
        assert archive.read("video.mp4") == video
        assert archive.read("prompts.md") == b"md"


class Bucket:
    def __init__(self):
        self.parts = []
        self.completed = False
        self.aborted = False

    def init_multipart_upload(self, key, headers):
        assert headers["Content-Type"] == "application/zip"
        return SimpleNamespace(upload_id="upload")

    def upload_part(self, key, upload_id, number, data):
        assert upload_id == "upload"
        assert number == len(self.parts) + 1
        self.parts.append(data)
        return SimpleNamespace(etag=str(number))

    def complete_multipart_upload(self, key, upload_id, parts):
        assert [part.part_number for part in parts] == list(range(1, len(self.parts) + 1))
        self.completed = True

    def abort_multipart_upload(self, key, upload_id):
        self.aborted = True


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_oss_material_archive_streams_ordered_parts_or_aborts(monkeypatch, fail):
    bucket = Bucket()
    monkeypatch.setattr(material_zip, "OssStorage", lambda: SimpleNamespace(bucket=bucket))
    monkeypatch.setattr(material_zip, "PART_BYTES", 128)
    video = b"video" * 100

    @asynccontextmanager
    async def open_source(url, client):
        async def chunks(_chunk_size):
            yield video
            if fail:
                raise RuntimeError("source disconnected")

        yield SimpleNamespace(aiter_bytes=chunks)

    monkeypatch.setattr(material_zip, "stream_public_download", open_source)
    progress, finishing = AsyncMock(), AsyncMock()
    args = "users/test/exports/sample.zip", [{"url": "https://legacy.example/shot.mp4", "arcname": "videos/01.mp4"}], "# Prompt", progress, finishing
    if fail:
        with pytest.raises(RuntimeError, match="source disconnected"):
            await material_zip.stream_material_zip(*args)
        assert bucket.parts and bucket.aborted and not bucket.completed
        finishing.assert_not_awaited()
    else:
        _, size = await material_zip.stream_material_zip(*args)
        zipped = b"".join(bucket.parts)
        assert len(zipped) == size and bucket.completed and not bucket.aborted
        with zipfile.ZipFile(io.BytesIO(zipped)) as bundle:
            assert bundle.namelist() == ["videos/01.mp4", "prompts.md"]
            assert bundle.read("videos/01.mp4") == video
            assert bundle.read("prompts.md") == b"# Prompt"
            assert bundle.testzip() is None
        progress.assert_awaited_once_with(1, len(video))
        finishing.assert_awaited_once_with(size, len(video))


@pytest.mark.asyncio
async def test_project_zip_preserves_nested_archives_and_deduplicates_names(monkeypatch):
    from app.material_exports.bundle import project_zip_members

    bucket = Bucket()
    monkeypatch.setattr(material_zip, "OssStorage", lambda: SimpleNamespace(bucket=bucket))
    monkeypatch.setattr(material_zip, "PART_BYTES", 128)
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as child:
        child.writestr("videos/01.mp4", b"video")
        child.writestr("prompts.md", b"# Prompt")
    child_zip = source.getvalue()

    @asynccontextmanager
    async def open_source(url, client):
        async def chunks(_chunk_size):
            yield child_zip

        yield SimpleNamespace(aiter_bytes=chunks)

    monkeypatch.setattr(material_zip, "stream_public_download", open_source)
    members = project_zip_members([("人物.zip", "https://legacy.example/one.zip"), ("人物.zip", "https://legacy.example/two.zip")])
    await material_zip.stream_material_zip("users/test/exports/project.zip", members, None, AsyncMock(), AsyncMock())
    with zipfile.ZipFile(io.BytesIO(b"".join(bucket.parts))) as bundle:
        assert bundle.namelist() == ["人物.zip", "人物 (2).zip"]
        assert all(bundle.read(name) == child_zip for name in bundle.namelist())
        assert bundle.testzip() is None
