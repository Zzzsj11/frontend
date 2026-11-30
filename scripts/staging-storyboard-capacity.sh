#!/usr/bin/env bash
# Run the large-batch proof with the deployed image on the MV test host.
set -euo pipefail
cd "$(dirname "$0")/.."
grep -Fxq 'DEPLOYMENT_TIER=test' .env.production
grep -Fxq 'TLS_DOMAIN=mv-test.epaipix.com' .env.production
sha="$(git rev-parse HEAD)"
export RELEASE_VERSION="git-$sha"
compose=(docker compose --env-file .env.production -f docker-compose.yml -f docker-compose.production.yml)
backend="$("${compose[@]}" ps -q backend)"
pg="$("${compose[@]}" ps -q postgres)"
redis="$("${compose[@]}" ps -q redis)"
backend_image="$(docker inspect -f '{{.Image}}' "$backend")"
backend_ref="$(docker inspect -f '{{.Config.Image}}' "$backend")"
[[ "$backend_ref" == */mv-agent-backend:"$RELEASE_VERSION" ]]
pg_image="$(docker inspect -f '{{.Image}}' "$pg")"
redis_image="$(docker inspect -f '{{.Image}}' "$redis")"

# Observe the actual release and existing account-level settings without issuing a model request.
url=https://mv-test.epaipix.com
curl -fsS --max-time 15 "$url/" >/dev/null
curl -fsS --max-time 15 "$url/api/health" | python3 -c 'import json, sys; assert json.load(sys.stdin)["ok"] is True'
curl -fsS --max-time 15 "$url/api/release" | python3 -c 'import json, os, sys; assert json.load(sys.stdin)["version"] == os.environ["RELEASE_VERSION"]'
docker exec -i "$backend" python - <<'PY'
import asyncio
import os
from sqlalchemy import func, select, text
from app.config import settings
from app.database import close_database, session_factory
from app.models import UserModel

async def read_settings():
    assert os.environ["DEPLOYMENT_TIER"] == "test" and settings.job_execution_mode == "worker"
    assert settings.video_queue_limit_per_user == 10000
    try:
        async with session_factory.begin() as db:
            await db.execute(text("SET TRANSACTION READ ONLY"))
            limits = (UserModel.daily_chat_limit, UserModel.daily_image_limit, UserModel.daily_video_limit)
            rows = await db.execute(select(*limits, func.count()).where(UserModel.deleted_at.is_(None)).group_by(*limits))
            print("Staging account quotas (text, image, video, account count):", [tuple(row) for row in rows])
        print("Staging video limits (account queue, global slots, model slots):", settings.video_queue_limit_per_user, settings.video_total_slots, settings.video_model_slots)
    finally:
        await close_database()

asyncio.run(read_settings())
PY

# The throwaway cluster has only a loopback interface. No ports or business volumes are mounted.
run="mv-batch-proof-$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')"
pg_name="$run-pg"
redis_name="$run-redis"
app_name="$run-api"
cleanup() {
  local name
  for name in "$app_name" "$redis_name" "$pg_name"; do
    if [[ "$(docker inspect -f '{{index .Config.Labels "mv.batch.proof"}}' "$name" 2>/dev/null || true)" == "$run" ]]; then
      docker rm -fv "$name" >/dev/null
    fi
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
common=(--pull never --label "mv.batch.proof=$run")
docker run -d "${common[@]}" --name "$pg_name" --network none --tmpfs /var/lib/postgresql/data:size=1g \
  -e POSTGRES_DB=mv_local_proof -e POSTGRES_USER=mv_local_proof -e POSTGRES_PASSWORD=synthetic-proof \
  "$pg_image" >/dev/null
docker run -d "${common[@]}" --name "$redis_name" --network "container:$pg_name" --tmpfs /data:size=64m \
  "$redis_image" redis-server --bind 127.0.0.1 --save '' --appendonly no >/dev/null
for _ in {1..60}; do
  if docker exec "$pg_name" pg_isready -h 127.0.0.1 -U mv_local_proof -d mv_local_proof >/dev/null 2>&1 &&
    [[ "$(docker exec "$redis_name" redis-cli ping 2>/dev/null || true)" == PONG ]]; then break; fi
  sleep 1
done
docker exec "$pg_name" pg_isready -h 127.0.0.1 -U mv_local_proof -d mv_local_proof
[[ "$(docker exec "$redis_name" redis-cli ping)" == PONG ]]
docker run --rm "${common[@]}" --name "$app_name" --network "container:$pg_name" \
  --mount "type=bind,src=$PWD/scripts/local_storyboard_batch_proof.py,dst=/proof/local_storyboard_batch_proof.py,readonly" \
  --mount "type=bind,src=$PWD/scripts/local_middleware_proof.py,dst=/proof/local_middleware_proof.py,readonly" \
  -e APP_ENV=development -e DEPLOYMENT_TIER=test -e TLS_DOMAIN=mv-test.epaipix.com \
  -e RUNTIME_SECRETS_FILE=/nonexistent/runtime-secrets -e APP_CORS_ORIGINS=http://127.0.0.1 \
  -e DATABASE_URL=postgresql+asyncpg://mv_local_proof:synthetic-proof@127.0.0.1:5432/mv_local_proof \
  -e REDIS_URL=redis://127.0.0.1:6379/0 -e PYTHONPATH=/srv/mvagent \
  -e JOB_EXECUTION_MODE=worker -e JWT_SECRET=synthetic-acceptance-at-least-32-bytes \
  -e LLM_CHANNEL= -e LLM_API_KEY=synthetic-only -e AIGC_TOKEN=synthetic-only -e ALL_IN_ONE_API_KEY= -e REFRESH_COOKIE_SECURE=false \
  --entrypoint sh "$backend_image" -ec 'python -m alembic upgrade head && python /proof/local_storyboard_batch_proof.py'
