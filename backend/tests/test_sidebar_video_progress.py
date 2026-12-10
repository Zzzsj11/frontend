from uuid import uuid4

from test_multi_user import create_and_login_user

from app.database import session_factory
from app.models import ProjectModel, ProjectTaskModel, ShotAssetModel, StoryboardLineModel, utcnow


async def test_sidebar_counts_are_owned_paginated_and_match_initial_directory(client):
    prefix = uuid4().hex
    owner, headers = create_and_login_user(client, "sidebar-" + prefix[:8])
    other = client.get("/api/auth/me").json()["id"]
    task_ids = [prefix + str(i) for i in range(5)]
    line_ids = [prefix + "-line-" + str(i) for i in range(4)]
    deleted = utcnow()

    async with session_factory.begin() as db:
        for code, user in (("open", owner), ("closed", owner), ("foreign", other)):
            db.add(ProjectModel(id=prefix + code, user_id=user, name=code, deleted_at=deleted if code == "closed" else None))
        await db.flush()
        for i, code in enumerate(("open", "open", "open", "closed", "foreign")):
            db.add(ProjectTaskModel(id=task_ids[i], project_id=prefix + code, title=code, deleted_at=deleted if i == 2 else None))
        await db.flush()
        for i, line in enumerate(line_ids):
            db.add(StoryboardLineModel(id=line, project_task_id=task_ids[0], deleted_at=deleted if i == 3 else None))
        await db.flush()
        # Two available versions count once. A deleted version or an empty URL cannot complete a line.
        for index, (line, url, removed) in enumerate(((0, "a", False), (0, "b", False), (1, "c", True), (2, "", False), (3, "d", False))):
            db.add(
                ShotAssetModel(
                    id=prefix + "-asset-" + str(index),
                    storyboard_line_id=line_ids[line],
                    video_url=url,
                    cover_url="",
                    duration=1,
                    is_current=index == 0,
                    deleted_at=deleted if removed else None,
                )
            )

    endpoint = "/api/sidebar/video-progress"
    first = client.get(endpoint, params={"limit": 1}, headers=headers)
    assert first.status_code == 200
    assert first.json() == {"progress": {task_ids[0]: {"completed": 1, "total": 3}}, "nextCursor": task_ids[0]}
    second = client.get(endpoint, params={"limit": 1, "after": first.json()["nextCursor"]}, headers=headers)
    assert second.json() == {"progress": {task_ids[1]: {"completed": 0, "total": 0}}, "nextCursor": None}
    assert client.get(endpoint, params={"after": task_ids[1]}, headers=headers).json() == {"progress": {}, "nextCursor": None}
    assert client.get(endpoint, params={"limit": 501}, headers=headers).status_code == 422

    directory = client.get("/api/projects", headers=headers).json()
    expected = {t["id"]: t["videoProgress"] for p in directory for t in p["tasks"]}
    assert client.get(endpoint, headers=headers).json() == {"progress": expected, "nextCursor": None}
