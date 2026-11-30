"""Host-local receipts for release acceptance. Run under deploy.sh's exclusive lock."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STATE = Path(".deployment/rollout")
GIT_VERSION = re.compile(r"git-[0-9a-f]{40}")
FRONTEND_FILES = {
    "Dockerfile",
    "index.html",
    "package.json",
    "package-lock.json",
    "vite.config.ts",
    "tsconfig.json",
    "tsconfig.app.json",
    "tsconfig.node.json",
    ".dockerignore",
}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def save(name, data):
    STATE.mkdir(exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as stream:
        json.dump(data, stream)
    os.replace(stream.name, STATE / name)


def load(name):
    try:
        return json.loads((STATE / name).read_text())
    except FileNotFoundError:
        raise SystemExit(f"No verified {name} receipt; use full deployment") from None


def check_frontend_sources(base, version, rollback):
    require(
        GIT_VERSION.fullmatch(base) and GIT_VERSION.fullmatch(version),
        "Frontend rollout requires two Git release versions",
    )
    head = run("git", "rev-parse", "HEAD")
    require(
        head == version[4:] or (rollback and head == base[4:]),
        "Unexpected release checkout",
    )
    require(not run("git", "status", "--porcelain"), "Dirty release checkout")
    paths = (
        subprocess.check_output(
            [
                "git",
                "diff",
                "--no-renames",
                "--name-only",
                "-z",
                base[4:],
                version[4:],
                "--",
            ]
        )
        .decode()
        .split("\0")
    )
    require(
        all(
            not p or p in FRONTEND_FILES or p.startswith(("src/", "public/"))
            for p in paths
        ),
        "Changed backend, migrations, deployment or other shared inputs; use full deployment",
    )


def candidate(compose, version):
    config = json.loads(run(*compose, "--profile", "*", "config", "--format", "json"))
    refs = {k: config["services"][k]["image"] for k in ("backend", "frontend")}
    ids = {
        k: run("docker", "image", "inspect", "-f", "{{.Id}}", ref)
        for k, ref in refs.items()
    }
    require(all(ids.values()), "Cannot resolve candidate image IDs")
    expected_ids = {k: os.getenv(f"DEPLOY_EXPECT_{k.upper()}_IMAGE_ID") for k in refs}
    if any(expected_ids.values()):
        require(expected_ids == ids, "Candidate differs from the accepted test images")
    required = {"frontend", "backend", "postgres", "redis"}
    if (
        config["services"]["backend"]["environment"].get("JOB_EXECUTION_MODE")
        == "worker"
    ):
        workers = {name for name in config["services"] if name.startswith("worker-")}
        if os.environ.get("RUN_MIGRATIONS", "1") == "0":
            workers -= {"worker-render", "worker-wan", "worker-seedance"}
        required.update(workers)
    for service in config["services"].values():
        image = service.get("image")
        if image in refs.values() and image.endswith(":" + version):
            service["image"] = image.rsplit(":", 1)[0] + ":<release>"
        environment = service.get("environment", {})
        if environment.get("RELEASE_VERSION") == version:
            environment["RELEASE_VERSION"] = "<release>"
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode())
    files = {
        Path(s["file"])
        for s in [
            *config.get("secrets", {}).values(),
            *config.get("configs", {}).values(),
        ]
        if "file" in s
    }
    files.update(
        Path(f)
        for f in (
            ".env.production",
            "backend/.env",
            "backend/.env.chat",
            "docker/nginx-tls.conf",
            "backend/.runtime_secrets.env",
            "backend/.postgres_password",
        )
        if Path(f).exists()
    )
    if os.getenv("DEPLOY_TLS") == "1":
        for name in ("fullchain.pem", "privkey.pem"):
            files.add(Path(os.environ["TLS_CERT_DIR"]) / name)
    for path in sorted(files):
        digest.update(
            str(path).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest()
        )
    return {"config": digest.hexdigest(), "images": ids, "services": sorted(required)}


def healthy_containers(records, wait):
    deadline = time.monotonic() + 30
    while True:
        items = json.loads(run("docker", "inspect", *records))
        starting = any(
            item["State"]["Running"]
            and item["State"].get("Health", {}).get("Status") == "starting"
            for item in items
        )
        if not wait or not starting or time.monotonic() >= deadline:
            return items
        time.sleep(1)


def snapshot(compose, images, services, *, strict_health):
    records = run(*compose, "--profile", "*", "ps", "--all", "-q").splitlines()
    require(records, "No release containers")
    result = {}
    # Keep inspected environment and full container configuration out of the receipt.
    for item in healthy_containers(records, strict_health):
        if not item["State"]["Running"]:
            continue
        labels = item["Config"]["Labels"]
        name = labels["com.docker.compose.service"]
        require(
            labels.get("com.docker.compose.oneoff", "").lower() != "true",
            f"Unexpected running one-off container for {name}",
        )
        require(name not in result, f"Multiple running instances for {name}")
        if strict_health:
            require(
                item["State"].get("Health", {}).get("Status") == "healthy",
                f"{name} is not healthy",
            )
        expected = images.get("backend" if name.startswith("worker-") else name)
        if expected:
            require(item["Image"] == expected, f"Unexpected running image for {name}")
        result[name] = item["Id"]
    require(
        set(result) == set(services), "Unexpected or missing active release services"
    )
    migrations = run(
        *compose,
        "exec",
        "-T",
        "postgres",
        "sh",
        "-ec",
        """psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c 'SELECT version_num FROM alembic_version ORDER BY version_num' """,
    )
    require(migrations, "Missing migration version")
    return {"containers": result, "migrations": migrations}


def main():
    action, mode, version, current, *compose = sys.argv[1:]
    if action == "rollback-mode":
        previous = (
            json.loads((STATE / "accepted.json").read_text())
            if (STATE / "accepted.json").is_file()
            else {}
        )
        print(
            "frontend-only"
            if previous.get("version") == current
            and previous.get("frontend_base") == version
            else "full"
        )
        return
    if action == "alias":
        previous = load("accepted.json")
        check_frontend_sources(current, version, False)
        require(previous["version"] == current, "Unexpected release baseline")
        config = json.loads(run(*compose, "config", "--format", "json"))
        image = config["services"]["backend"]["image"]
        require(image.endswith(":" + version), "Expected a versioned backend tag")
        ident = previous["images"]["backend"]
        found = run("docker", "image", "ls", "--no-trunc", "--quiet", image)
        require(
            not found
            or run("docker", "image", "inspect", "-f", "{{.Id}}", image) == ident,
            "Candidate tag already points to another image",
        )
        if not found:
            subprocess.run(["docker", "tag", ident, image], check=True)
        return
    release = candidate(compose, version)
    if action == "start":
        frontend_base = None
        frontend_base_image = None
        if mode == "frontend-only":
            previous = load("accepted.json")
            rollback = os.getenv("FRONTEND_ROLLBACK") == "1"
            check_frontend_sources(current, version, rollback)
            require(
                previous["version"] == current and previous.get("normal_topology"),
                "No normal rollout baseline for current release",
            )
            if rollback:
                require(
                    previous.get("frontend_base") == version
                    and previous.get("frontend_base_image")
                    == release["images"]["frontend"],
                    "Frontend rollback image differs from the previously accepted image",
                )
            frontend_base = current
            frontend_base_image = previous["images"]["frontend"]
            if version == current:
                require(
                    previous["mode"] == mode
                    and previous["images"]["frontend"] == release["images"]["frontend"],
                    "Same-version rollout must retain its accepted mode and frontend image",
                )
                frontend_base = previous["frontend_base"]
                frontend_base_image = previous["frontend_base_image"]
            require(
                previous["config"] == release["config"]
                and previous["images"]["backend"] == release["images"]["backend"],
                "Runtime configuration, secrets or backend changed; use full deployment",
            )
            require(
                snapshot(
                    compose, previous["images"], release["services"], strict_health=True
                )
                == previous["runtime"],
                "Live services or migration version changed",
            )
        save(
            "pending.json",
            {
                **release,
                "version": version,
                "base": current,
                "mode": mode,
                "normal_topology": os.environ.get("RUN_MIGRATIONS", "1") != "0",
                "frontend_base": frontend_base,
                "frontend_base_image": frontend_base_image,
            },
        )
        return
    state = load("pending.json")
    require(
        state["version"] == version
        and state["base"] == current
        and state["images"] == release["images"]
        and state["config"] == release["config"],
        "Changed candidate, baseline, runtime configuration or secrets; full deployment required",
    )
    require(
        state["normal_topology"] == (os.environ.get("RUN_MIGRATIONS", "1") != "0"),
        "Changed rollback mode",
    )
    live = snapshot(
        compose, state["images"], release["services"], strict_health=action != "ready"
    )
    if action == "ready":
        if mode == "frontend-only":
            baseline = load("accepted.json")["runtime"]
            require(
                live["migrations"] == baseline["migrations"]
                and all(
                    baseline["containers"].get(key) == ident
                    for key, ident in live["containers"].items()
                    if key != "frontend"
                ),
                "Non-frontend runtime changed during rollout",
            )
        state["runtime"] = live
        save("pending.json", state)
    else:
        require(
            live == state.get("runtime"),
            "Missing post-cutover checkpoint or changed containers/migrations; full deployment required",
        )
        if action == "commit":
            save("accepted.json", state)
            print(state["mode"])
        else:
            require(action == "resume", "Unknown rollout action")


if __name__ == "__main__":
    main()
