"""Seal a tested pair of MV images and deploy that exact pair from a trusted bundle."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("backend", "frontend")
DOMAINS = {"test": "mv-test.epaipix.com", "production": "mv.epaipix.com"}


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def check_sha(sha):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Provide the full tested Git SHA")
    if output("git", "rev-parse", "HEAD") != sha or output(
        "git", "status", "--porcelain"
    ):
        raise ValueError("Expected a clean checkout of the exact release SHA")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def environment(tier, sha):
    # Both deployment tiers historically use .env.production.
    fields = dict(
        line.split("=", 1)
        for line in Path(".env.production").read_text().splitlines()
        if re.match(r"^(DEPLOYMENT_TIER|TLS_DOMAIN)=", line)
    )
    if fields != {"DEPLOYMENT_TIER": tier, "TLS_DOMAIN": DOMAINS[tier]}:
        raise ValueError(f"Expected the {tier} host and its matching domain")
    os.environ.update(
        DEPLOY_ENV="production",
        DEPLOYMENT_TIER=tier,
        TLS_DOMAIN=DOMAINS[tier],
        RELEASE_VERSION="git-" + sha,
        PROJECT_DIR=str(ROOT),
        DOMAIN=DOMAINS[tier],
    )


COMPOSE = [
    "docker",
    "compose",
    "--env-file",
    ".env.production",
    "-f",
    "docker-compose.yml",
    "-f",
    "docker-compose.production.yml",
]


def tags(sha):
    services = json.loads(output(*COMPOSE, "config", "--format", "json"))["services"]
    refs = {service: services[service]["image"] for service in SERVICES}
    if not all(
        ref.endswith(f"/mv-agent-{service}:git-{sha}")
        and not any(c.isspace() for c in ref)
        for service, ref in refs.items()
    ):
        raise ValueError("Expected one versioned image reference per service")
    return refs


def image_ids(refs):
    ids = {
        service: output("docker", "image", "inspect", "-f", "{{.Id}}", ref)
        for service, ref in refs.items()
    }
    if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in ids.values()):
        raise ValueError("Unexpected immutable image ID")
    return ids


def running_snapshot(images, services):
    from rollout_state import snapshot

    return snapshot(COMPOSE, images, services, strict_health=True)


def live(sha, images):
    info = json.loads(Path(".deployment/info.json").read_text())
    record = json.loads(Path(".deployment/rollout/accepted.json").read_text())
    if not (
        info["version"] == record["version"] == "git-" + sha
        and info["deployMode"] == record["mode"]
        and record["normal_topology"]
        and record["images"] == images
        and record["runtime"] == running_snapshot(images, record["services"])
    ):
        raise ValueError("Live release differs from the completed deployment")
    return info


@contextmanager
def deployment_lock():
    Path(".deployment").mkdir(exist_ok=True)
    with Path(".deployment/deploy.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def accept(sha, destination, checks):
    if not checks:
        raise ValueError(
            "Supply the release-specific staging acceptance command after --"
        )
    environment("test", sha)
    with deployment_lock():
        if destination.exists():
            raise ValueError("Use a new bundle directory for each acceptance run")
        check_sha(sha)
        refs = tags(sha)
        images = image_ids(refs)
        info = live(sha, images)
        subprocess.run(["scripts/online-health-check.sh"], check=True)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            folder = Path(temporary) / "bundle"
            folder.mkdir(mode=0o700)
            archive = folder / "images.tar"
            subprocess.run(
                ["docker", "image", "save", "-o", archive, *refs.values()], check=True
            )
            subprocess.run(checks, check=True)
            check_sha(sha)
            if info != live(sha, images) or images != image_ids(refs):
                raise ValueError("Release changed during acceptance")
            receipt = {
                "format": 1,
                "tier": "test",
                "sha": sha,
                "tags": refs,
                "images": images,
                "archive_sha256": digest(archive),
                "accepted_at": datetime.now(timezone.utc).isoformat(),
                "mode": info["deployMode"],
            }
            (folder / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
            if destination.exists():
                raise ValueError("Bundle directory already exists")
            folder.rename(destination)
    print("Accepted receipt SHA-256:", digest(destination / "receipt.json"), flush=True)


def promote(sha, bundle, expected_receipt):
    environment("production", sha)
    check_sha(sha)
    receipt_file = bundle / "receipt.json"
    if digest(receipt_file) != expected_receipt:
        raise ValueError("Acceptance receipt checksum differs from the staging record")
    receipt = json.loads(receipt_file.read_text())
    refs = tags(sha)
    if (receipt["format"], receipt["tier"], receipt["sha"], receipt["tags"]) != (
        1,
        "test",
        sha,
        refs,
    ):
        raise ValueError("Bundle identity differs from the production candidate")
    mode = receipt["mode"]
    images = receipt["images"]
    if (
        mode not in ("full", "frontend-only")
        or set(images) != set(SERVICES)
        or not all(
            re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in images.values()
        )
    ):
        raise ValueError("Invalid accepted image IDs or deployment mode")
    archive = bundle / "images.tar"
    if digest(archive) != receipt["archive_sha256"]:
        raise ValueError("Image archive checksum mismatch")
    with deployment_lock():
        for service, ref in refs.items():
            existing = output("docker", "image", "ls", "--no-trunc", "--quiet", ref)
            if (
                existing
                and output("docker", "image", "inspect", "-f", "{{.Id}}", ref)
                != images[service]
            ):
                raise ValueError(
                    f"Versioned {service} tag already identifies a different image"
                )
        subprocess.run(["docker", "image", "load", "-i", archive], check=True)
        if images != image_ids(refs):
            raise ValueError("Loaded image IDs differ from staging")
    os.environ.update(
        DEPLOY_SKIP_PULL="1",
        RUN_MIGRATIONS="1",
        DEPLOY_MODE=mode,
        DEPLOY_EXPECT_FRONTEND_IMAGE_ID=images["frontend"],
        DEPLOY_EXPECT_BACKEND_IMAGE_ID=images["backend"],
    )
    if mode == "full":
        subprocess.run(["python3", "scripts/configure-single-platform.py"], check=True)
    subprocess.run(["scripts/deploy.sh", "git-" + sha], check=True)
    with deployment_lock():
        live(sha, images)
        subprocess.run(["scripts/online-health-check.sh"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    staging = sub.add_parser(
        "accept", help="Run on the test host after staging deployment"
    )
    staging.add_argument("sha")
    staging.add_argument("bundle", type=Path)
    staging.add_argument("checks", nargs=argparse.REMAINDER)
    production = sub.add_parser(
        "promote", help="Run on the production host after authorized transfer"
    )
    production.add_argument("sha")
    production.add_argument("bundle", type=Path)
    production.add_argument(
        "receipt_sha256", help="Checksum recorded by the trusted staging host"
    )
    args = parser.parse_args()
    bundle = args.bundle.resolve()
    os.chdir(ROOT)
    if args.action == "accept":
        checks = args.checks[1:] if args.checks[:1] == ["--"] else args.checks
        accept(args.sha, bundle, checks)
    else:
        promote(args.sha, bundle, args.receipt_sha256)


if __name__ == "__main__":
    main()
