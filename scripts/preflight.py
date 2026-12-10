"""Verify the native gates in parallel and reuse proven stages in this checkout."""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".codex-build" / "preflight"
LANES = (
    ("lint-backend", "migration-head-check", "test-backend"),
    ("lint-frontend", "test-frontend", "build"),
    ("test-export-worker",),
)
OUTPUTS = {"build": "dist", "test-backend": "backend/.coverage"}


def add(digest, value):
    digest.update(len(value).to_bytes(8, "big"))
    digest.update(value)


def hash_path(digest, path, *, ignore=(), ancestors=frozenset()):
    """Frame names, modes, link targets and contents, including deleted tracked files."""
    add(digest, os.fsencode(path.name))
    if path.is_symlink():
        add(digest, os.fsencode(os.readlink(path)))
    try:
        info = path.stat()
    except FileNotFoundError:
        add(digest, b"missing")
        return
    add(digest, str(info.st_mode).encode())
    if stat.S_ISDIR(info.st_mode):
        identity = info.st_dev, info.st_ino
        if identity in ancestors:
            return
        for child in sorted(path.iterdir()):
            if child.name not in ignore:
                hash_path(
                    digest, child, ignore=ignore, ancestors=ancestors | {identity}
                )
        add(digest, b"end-directory")
    elif stat.S_ISREG(info.st_mode):
        with path.open("rb") as stream:
            add(digest, hashlib.file_digest(stream, "sha256").digest())


def fingerprint():
    digest = hashlib.sha256()
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
    )
    inputs = {ROOT / os.fsdecode(f) for f in files.split(b"\0") if f}
    # Vite and the API can load ignored local configuration.
    for directory in (ROOT, ROOT / "backend", ROOT / "e2e"):
        inputs.update(directory.glob(".env*"))
    inputs.update(
        [ROOT / "backend/.provider_config.py", ROOT / "backend/.runtime_secrets.env"]
    )
    if secret_path := os.getenv("RUNTIME_SECRETS_FILE"):
        inputs.add(Path(secret_path))
    for path in sorted(inputs):
        add(digest, os.fsencode(path))
        hash_path(digest, path)
    # Include locally installed packages as well as the repository lockfiles.
    hash_path(digest, ROOT / "backend/.venv", ignore={"__pycache__", ".DS_Store"})
    hash_path(
        digest,
        ROOT / "node_modules",
        ignore={".tmp", ".vite", ".vite-temp", ".cache", ".DS_Store"},
    )
    for tool in ("make", "bash", "node", "npm", "ffmpeg", "ffprobe", "git", "go"):
        if resolved := shutil.which(tool):
            add(digest, os.fsencode(resolved))
            hash_path(digest, Path(resolved))
            if tool == "npm":
                add(digest, subprocess.check_output([resolved, "--version"], cwd=ROOT))
    add(digest, (sys.version + platform.platform()).encode())
    # Only hashes land in receipts, including for credentials and local settings.
    # A final command in a shell may run at a different SHLVL. Neither the
    # nesting depth nor the shell's last command is input to these gates.
    housekeeping = {"PREFLIGHT_FRESH", "SHLVL", "_"}
    env = {k: v for k, v in os.environ.items() if k not in housekeeping}
    add(digest, json.dumps(env, sort_keys=True).encode())
    return digest.hexdigest()


def output_digest(stage):
    if stage not in OUTPUTS:
        return ""
    path = ROOT / OUTPUTS[stage]
    if not path.exists() or (stage == "build" and not (path / "index.html").is_file()):
        return None
    digest = hashlib.sha256()
    hash_path(digest, path)
    return digest.hexdigest()


def read_receipt(path):
    try:
        record = json.loads(path.read_text())
        return record if isinstance(record, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def run_stage(stage, key, records, fresh):
    output = output_digest(stage)
    prior = records.get(stage)
    start = time.monotonic()
    reused = (
        not fresh and output is not None and prior == {"key": key, "output": output}
    )
    if not reused:
        print(f"[{stage}] running", flush=True)
        subprocess.run(["make", stage], cwd=ROOT, check=True)
        output = output_digest(stage)
        if output is None:
            raise RuntimeError(f"{stage} completed without its expected output")
    elapsed = round(time.monotonic() - start, 2)
    print(f"[{stage}] {'reused' if reused else 'passed'} ({elapsed}s)", flush=True)
    return {"key": key, "output": output}, {
        "stage": stage,
        "reused": reused,
        "seconds": elapsed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("lite", "full"))
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        key = fingerprint()
        previous = read_receipt(CACHE / "stages.json")
        # On failure or interruption no stale success record survives.
        (CACHE / "stages.json").unlink(missing_ok=True)
        (CACHE / "passed.json").unlink(missing_ok=True)
        records, results = {}, []
        fresh = os.getenv("PREFLIGHT_FRESH") == "1"

        def run(lane):
            for stage in lane:
                record, result = run_stage(stage, key, previous, fresh)
                records[stage] = record
                results.append(result)

        try:
            with ThreadPoolExecutor(max_workers=len(LANES)) as pool:
                list(pool.map(run, LANES))
            if args.mode == "full":
                _, result = run_stage("test-middleware", key, {}, True)
                results.append(result)
        finally:
            if fingerprint() != key:
                raise RuntimeError("预检期间输入发生了变化，请对最终候选重新运行预检")
            write_receipt("stages.json", records)
        write_receipt(
            "passed.json", {"mode": args.mode, "fingerprint": key, "stages": results}
        )


def write_receipt(name, record):
    tmp = CACHE / (name + ".tmp")
    tmp.write_text(json.dumps(record, indent=2) + "\n")
    tmp.replace(CACHE / name)


if __name__ == "__main__":
    main()
