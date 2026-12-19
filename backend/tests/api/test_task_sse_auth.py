"""P1-1：启用 API 鉴权时任务 SSE 必须使用 Bearer/X-API-Key，并在未授权时返回明确 envelope。"""

from __future__ import annotations

import time

from tests.conftest import REGION_GEOMETRY_WGS84, make_client, make_settings, task_events


def test_task_sse_requires_bearer_token_and_accepts_read_role():
    settings = make_settings(
        api_auth_enabled=True,
        api_read_token="read-sse-token",
        api_write_token="write-sse-token",
        api_admin_token="admin-sse-token",
        rate_limit_per_minute=0,
    )
    read_headers = {"Authorization": "Bearer read-sse-token"}
    write_headers = {"Authorization": "Bearer write-sse-token"}
    with make_client(settings) as c:
        region = c.post(
            "/api/v1/regions/drawing",
            json={"geometry": REGION_GEOMETRY_WGS84, "coordinateSystem": "WGS84"},
            headers=write_headers,
        )
        assert region.status_code == 200, region.text
        created = c.post(
            "/api/v1/analyses",
            json={
                "region": {"regionId": region.json()["data"]["regionId"]},
                "applicationType": "PHARMACY",
                "userPrompt": "分析药店覆盖，推荐 1 家，服务半径 800 米",
                "dataMode": "MOCK",
            },
            headers=write_headers,
        )
        assert created.status_code == 202, created.text
        task_id = created.json()["data"]["taskId"]
        deadline = time.time() + 30
        status = ""
        while time.time() < deadline:
            polled = c.get(f"/api/v1/tasks/{task_id}", headers=read_headers)
            assert polled.status_code == 200, polled.text
            status = polled.json()["data"]["status"]
            if status in {"COMPLETED", "FAILED", "CANCELLED"}:
                break
            time.sleep(0.03)
        assert status == "COMPLETED"

        missing = c.get(f"/api/v1/tasks/{task_id}/events")
        assert missing.status_code == 401 and missing.json()["code"] == "AUTH_REQUIRED"
        bad = c.get(f"/api/v1/tasks/{task_id}/events", headers={"Authorization": "Bearer wrong-token"})
        assert bad.status_code == 401 and bad.json()["code"] == "AUTH_REQUIRED"
        events = task_events(c, task_id, headers=read_headers)
        assert events and events[-1]["eventType"] == "task_completed"

        # X-API-Key 等价方式也可读；角色不足时 403 FORBIDDEN_ROLE（而不是伪装成空流）
        events_via_xkey = task_events(c, task_id, headers={"X-API-Key": "read-sse-token"})
        assert events_via_xkey[-1]["eventType"] == "task_completed"
