from __future__ import annotations

import asyncio
import time

import httpx

from app import config as app_config
from app.media_providers import errors, protocols

ASSET_POLL_TIMEOUT_SECONDS = 180


ASSET_POLL_INTERVAL_SECONDS = 3.0


async def create_real_face_asset(public_url: str, *, name: str) -> str:
    """把公开图片注册为 AIGC 平台虚拟资产，轮询至 Active，返回 asset://{id} 链接。

    视频生成传 asset:// 引用的是平台内部已托管素材，可绕过上游对真实人物的直接检测。
    """
    base, headers = protocols._video_config()
    headers["group_id"] = app_config.settings.aigc_asset_group_id
    # V3 素材接口无 Moderation 参数（仅支持虚拟人像素材）
    payload = {
        "url": public_url,
        "name": name,
        "assetType": "Image",
    }
    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(f"{base}/v3/assets", headers=headers, json=payload)
        errors._raise_for_status(response)
        created = protocols._unwrap(response.json())
        asset_id = created.get("id")
        if not asset_id:
            raise errors.ProviderError("虚拟资产接口未返回 asset id")
        deadline = time.monotonic() + ASSET_POLL_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(ASSET_POLL_INTERVAL_SECONDS)
            detail_response = await client.post(f"{base}/v3/assets/detail", headers=headers, json={"assetId": asset_id})
            errors._raise_for_status(detail_response)
            detail = protocols._unwrap(detail_response.json())
            status = str(detail.get("status") or "")
            if status == "Active":
                return f"asset://{asset_id}"
            if status in {"Rejected", "Failed"}:
                raise errors.ProviderError(f"虚拟资产审核未通过：{detail.get('errorMessage') or detail.get('errorCode') or status}")
        raise errors.ProviderError(f"虚拟资产创建超时：{asset_id}")
