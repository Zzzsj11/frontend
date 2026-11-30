#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"

env_name="${DEPLOY_ENV:-production}"
env_file=".env.${env_name}"
test -f "$env_file" || { echo "missing $env_file"; exit 1; }
test -z "$(git status --porcelain)" || { echo "working tree must be clean"; exit 1; }

if [[ "${DEPLOY_MODE:-full}" == resume-acceptance ]]; then
  DEPLOY_SKIP_PULL=1 exec ./scripts/deploy.sh "git-$(git rev-parse HEAD)"
fi
if [[ "$env_name" == production && "${DEPLOY_MODE:-full}" == full ]]; then
  DEPLOY_ENV=production python3 scripts/configure-single-platform.py
fi

sha="$(git rev-parse HEAD)"
version="git-${sha}"
export RELEASE_VERSION="$version"

echo "building immutable local images for $version"
builder=(docker compose --env-file "$env_file" -f docker-compose.yml -f docker-compose.local-release.yml)
if [[ "${DEPLOY_MODE:-full}" == frontend-only ]]; then
  current=$(python3 -c 'import json; print(json.load(open(".deployment/info.json"))["version"])')
  python3 scripts/rollout_state.py alias frontend-only "$version" "$current" "${builder[@]}"
  "${builder[@]}" build frontend
else
  "${builder[@]}" build frontend backend
fi

echo "deploying $version without a remote registry pull"
DEPLOY_ENV="$env_name" DEPLOY_SKIP_PULL=1 ./scripts/deploy.sh "$version"
