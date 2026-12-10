from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Response

from app.database import database_ok
from app.redis_store import redis_ok

router = APIRouter()


@router.get("/api/health")
async def health(response: Response) -> dict:
    postgres, redis = await database_ok(), await redis_ok()
    if not postgres or not redis:
        response.status_code = 503
    return {"ok": postgres and redis}


@router.get("/api/release")
async def release_info() -> dict:
    """返回实际部署完成标识；文件由部署脚本在全部服务健康后更新。"""
    path = Path("/run/deployment/info.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": None, "deployedAt": None}
    return {
        "version": str(payload.get("version") or "") or None,
        "deployedAt": str(payload.get("deployedAt") or "") or None,
    }
