"""Local release checks must never reuse changed inputs or failed stages."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from threading import Barrier

import pytest

path = Path(__file__).resolve().parents[2] / "scripts/preflight.py"
spec = importlib.util.spec_from_file_location("preflight", path)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".codex-build/\nnode_modules/\ndist/\n.coverage\n.env\n")
    (tmp_path / "backend").mkdir()
    config = tmp_path / "Makefile"
    config.write_text("source")
    subprocess.run(["git", "-C", str(tmp_path), "add", "Makefile", ".gitignore"], check=True)
    monkeypatch.setattr(preflight, "ROOT", tmp_path)
    monkeypatch.setattr(preflight, "CACHE", tmp_path / ".codex-build/preflight")
    monkeypatch.setattr(preflight.shutil, "which", lambda tool: None)
    monkeypatch.delenv("PREFLIGHT_FRESH", raising=False)
    return tmp_path


def test_fingerprint_covers_dirty_untracked_ignored_inputs_and_installed_dependencies(checkout, monkeypatch):
    keys = [preflight.fingerprint()]
    for file, contents in [("Makefile", "source2"), ("new.ts", "new"), ("backend/.env", "local-config"), ("node_modules/tool/index.js", "installed")]:
        target = checkout / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents)
        keys.append(preflight.fingerprint())
    (checkout / "new.ts").chmod(0o755)
    keys.append(preflight.fingerprint())
    (checkout / "Makefile").unlink()
    keys.append(preflight.fingerprint())
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k smoke")
    keys.append(preflight.fingerprint())
    assert len(set(keys)) == len(keys)


def test_parallel_lite_then_full_reuses_passed_native_gates_and_preserves_outputs(checkout, monkeypatch):
    calls = []
    barrier = Barrier(2)
    real = subprocess.run

    def invoke(cmd, **kwargs):
        if cmd[0] != "make":
            return real(cmd, **kwargs)
        stage = cmd[1]
        calls.append(stage)
        if stage in {"lint-frontend", "lint-backend"}:
            barrier.wait(timeout=5)
        if stage == "build":
            (checkout / "dist").mkdir(exist_ok=True)
            (checkout / "dist/index.html").write_text("verified web")
        if stage == "test-backend":
            (checkout / "backend/.coverage").write_text("verified tests")

    monkeypatch.setattr(preflight.subprocess, "run", invoke)
    monkeypatch.setattr(sys, "argv", ["preflight", "lite"])
    preflight.main()
    assert "test-export-worker" in calls
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["preflight", "full"])
    preflight.main()
    assert calls == ["test-middleware"]
    result = json.loads((preflight.CACHE / "passed.json").read_text())
    assert result["mode"] == "full" and sum(stage["reused"] for stage in result["stages"]) == 7
    calls.clear()
    (checkout / "dist/index.html").write_text("foreign build")
    (checkout / "backend/.coverage").unlink()
    preflight.main()
    assert sorted(calls) == ["build", "test-backend", "test-middleware"]


@pytest.mark.parametrize("change_source", [False, True])
def test_failure_or_midrun_edit_invalidates_success(checkout, monkeypatch, change_source):
    calls = []
    lanes_started = Barrier(2)
    real = subprocess.run

    def invoke(cmd, **kwargs):
        if cmd[0] != "make":
            return real(cmd, **kwargs)
        if cmd[1] in {"lint-backend", "lint-frontend"}:
            lanes_started.wait(timeout=5)
        if cmd[1] == "lint-backend":
            if change_source:
                (checkout / "Makefile").write_text("edited while testing")
            else:
                raise subprocess.CalledProcessError(1, cmd)
        calls.append(cmd[1])

    monkeypatch.setattr(preflight, "OUTPUTS", {})
    monkeypatch.setattr(preflight.subprocess, "run", invoke)
    monkeypatch.setattr(sys, "argv", ["preflight", "lite"])
    preflight.CACHE.mkdir(parents=True)
    (preflight.CACHE / "passed.json").write_text("{}")
    with pytest.raises(RuntimeError if change_source else subprocess.CalledProcessError):
        preflight.main()
    assert not (preflight.CACHE / "passed.json").exists()
    records = preflight.read_receipt(preflight.CACHE / "stages.json")
    assert "lint-backend" not in records
    assert bool(records) is (not change_source)


def test_shell_bookkeeping_does_not_invalidate_stages(checkout, monkeypatch):
    key = preflight.fingerprint()
    monkeypatch.setenv("SHLVL", "12")
    monkeypatch.setenv("_", "unrelated-shell-command")
    assert preflight.fingerprint() == key
