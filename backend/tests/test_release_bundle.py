"""Isolated stage-to-production transfer, including a staging host advancing after acceptance."""

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "scripts/release_bundle.py"
spec = importlib.util.spec_from_file_location("release_bundle", SOURCE)
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)
SHA = "a" * 40
VERSION = "git-" + SHA
IDS = {service: "sha256:" + hashlib.sha256(service.encode()).hexdigest() for service in bundle.SERVICES}
REFS = {s: f"local/mv-agent-{s}:{VERSION}" for s in IDS}


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bundle, "ROOT", tmp_path)
    monkeypatch.setattr(bundle, "os", SimpleNamespace(environ={}))
    (tmp_path / ".deployment/rollout").mkdir(parents=True)
    info = tmp_path / ".deployment/info.json"
    info.write_text(json.dumps({"version": VERSION, "deployMode": "frontend-only"}))
    (tmp_path / ".deployment/rollout/accepted.json").write_text(
        json.dumps(
            {
                "version": VERSION,
                "mode": "frontend-only",
                "images": IDS,
                "normal_topology": True,
                "services": ["frontend", "backend", "worker-render"],
                "runtime": {**IDS, "worker-render": IDS["backend"]},
            }
        )
    )
    runs = []
    host = SimpleNamespace(
        bundle=tmp_path / "accepted", info=info, runs=runs, running={**IDS, "worker-render": IDS["backend"]}, local_ids=dict(IDS), existing_refs=set(), checks_ok=True
    )

    def output(*cmd):
        if cmd[:2] == ("git", "rev-parse"):
            return SHA
        if cmd[:2] == ("git", "status"):
            return ""
        if cmd[:3] == ("docker", "image", "ls"):
            return "present" if cmd[-1] in host.existing_refs else ""
        if "config" in cmd:
            return json.dumps({"services": {s: {"image": r} for s, r in REFS.items()}})
        if cmd[:3] == ("docker", "image", "inspect"):
            return host.local_ids[next(s for s, r in REFS.items() if r == cmd[-1])]
        raise AssertionError(cmd)

    def run(cmd, check):
        assert check
        runs.append(cmd)
        if cmd == ["business-check"] and not host.checks_ok:
            raise RuntimeError("acceptance failed")
        if cmd[:3] == ["docker", "image", "save"]:
            Path(cmd[4]).write_bytes(b"synthetic image archive")
        if cmd[:1] == ["scripts/deploy.sh"]:
            mode = bundle.os.environ["DEPLOY_MODE"]
            assert bundle.os.environ["DEPLOY_EXPECT_BACKEND_IMAGE_ID"] == IDS["backend"]
            info.write_text(json.dumps({"version": VERSION, "deployMode": mode}))

    monkeypatch.setattr(bundle, "running_snapshot", lambda images, services: {s: host.running[s] for s in services})
    monkeypatch.setattr(bundle, "output", output)
    monkeypatch.setattr(bundle.subprocess, "run", run)
    set_tier("test")
    return host


def set_tier(tier):
    Path(".env.production").write_text(f"DEPLOYMENT_TIER={tier}\nTLS_DOMAIN={bundle.DOMAINS[tier]}\n")


def seal(host):
    bundle.accept(SHA, host.bundle, ["business-check"])
    return bundle.digest(host.bundle / "receipt.json")


@pytest.mark.parametrize("mode", ["frontend-only", "full"])
def test_promote_exact_accepted_images_after_staging_advances(hosts, mode):
    record = Path(".deployment/rollout/accepted.json")
    record.write_text(json.dumps({**json.loads(record.read_text()), "mode": mode}))
    hosts.info.write_text(json.dumps({"version": VERSION, "deployMode": mode}))
    checksum = seal(hosts)
    hosts.info.write_text(json.dumps({"version": "different"}))
    set_tier("production")
    bundle.promote(SHA, hosts.bundle, checksum)
    cutover = hosts.runs.index(["scripts/deploy.sh", VERSION])
    assert bundle.os.environ["DEPLOY_MODE"] == mode
    assert (["python3", "scripts/configure-single-platform.py"] in hosts.runs[:cutover]) == (mode == "full")


@pytest.mark.parametrize("mismatch", ["tier", "image", "worker", "checks", "rollback"])
def test_failed_acceptance_does_not_publish_bundle(hosts, mismatch):
    if mismatch == "tier":
        set_tier("production")
    elif mismatch == "image":
        hosts.running["frontend"] = "wrong"
    elif mismatch == "worker":
        hosts.running["worker-render"] = "wrong"
    elif mismatch == "rollback":
        record = Path(".deployment/rollout/accepted.json")
        record.write_text(json.dumps({**json.loads(record.read_text()), "normal_topology": False}))
    else:
        hosts.checks_ok = False
    with pytest.raises((ValueError, RuntimeError)):
        seal(hosts)
    assert not hosts.bundle.exists()


@pytest.mark.parametrize("corruption", ["archive", "receipt", "tier"])
def test_rejects_wrong_transfer_before_loading(hosts, corruption):
    checksum = seal(hosts)
    if corruption != "tier":
        set_tier("production")
        target = hosts.bundle / ("receipt.json" if corruption == "receipt" else "images.tar")
        target.write_text("corrupt")
    with pytest.raises(ValueError):
        bundle.promote(SHA, hosts.bundle, checksum)
    assert not any(cmd[:3] == ["docker", "image", "load"] for cmd in hosts.runs)


@pytest.mark.parametrize("existing", [True, False])
def test_wrong_candidate_cannot_reach_cutover(hosts, existing):
    checksum = seal(hosts)
    set_tier("production")
    hosts.local_ids["backend"] = IDS["frontend"]
    if existing:
        hosts.existing_refs.add(REFS["backend"])
    with pytest.raises(ValueError):
        bundle.promote(SHA, hosts.bundle, checksum)
    assert not any(cmd[0] == "scripts/deploy.sh" for cmd in hosts.runs)
    assert any(cmd[:3] == ["docker", "image", "load"] for cmd in hosts.runs) is not existing


def test_existing_bundle_never_repeats_business_acceptance(hosts):
    seal(hosts)
    hosts.runs.clear()
    with pytest.raises(ValueError, match="new bundle directory"):
        seal(hosts)
    assert hosts.runs == []
