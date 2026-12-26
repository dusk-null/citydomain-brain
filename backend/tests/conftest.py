"""pytest 公共配置：测试不读取真实 .env、不调用真实 LLM 或外部网络。"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "_env_file": None,
        "app_env": "test",
        "log_level": "WARNING",
        "deepseek_api_key": "",
        "agent_llm_enabled": False,
        "agent_loop_enabled": False,
        "llm_retry_backoff_seconds": 0.0,
        "agent_explanation_enabled": False,
        "amap_web_service_key": "",
        "amap_request_interval_seconds": 0.0,
        "amap_max_retries": 0,
        "data_mode": "MOCK",
        "osm_enabled": True,
        "osm_online_fallback_enabled": False,
        "osm_disk_cache_enabled": False,
        "network_diagnostics_enabled": False,
        "task_max_workers": 1,
        "database_url": "memory",
        "rate_limit_per_minute": 0,
        "sse_poll_interval_seconds": 0.02,
        "sse_heartbeat_seconds": 1.0,
        "mclp_time_limit_seconds": 1.0,
        "walking_dem_enabled": False,
        "walking_realtime_traffic_enabled": False,
        "cors_origins": "*",
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


def make_client(settings: Settings) -> TestClient:
    app = create_app(settings)
    return TestClient(app)


@pytest.fixture
def client(settings: Settings):
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


REGION_GEOMETRY_WGS84 = {
    "type": "Polygon",
    "coordinates": [
        [
            [113.92, 22.52],
            [113.95, 22.52],
            [113.95, 22.54],
            [113.92, 22.54],
            [113.92, 22.52],
        ]
    ],
}


def draw_region(client: TestClient, geometry: dict[str, Any] | None = None, coordinate_system: str = "WGS84") -> str:
    resp = client.post(
        "/api/v1/regions/drawing",
        json={"geometry": geometry or REGION_GEOMETRY_WGS84, "coordinateSystem": coordinate_system},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["regionId"]


def create_task(
    client: TestClient,
    region_id: str,
    *,
    prompt: str = "分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米",
    data_mode: str | None = "MOCK",
    analysis_config: dict[str, Any] | None = None,
    application_type: str = "PHARMACY",
    expected_status: int = 202,
) -> str:
    payload: dict[str, Any] = {
        "region": {"regionId": region_id},
        "applicationType": application_type,
        "userPrompt": prompt,
    }
    if data_mode is not None:
        payload["dataMode"] = data_mode
    if analysis_config is not None:
        payload["analysisConfig"] = analysis_config
    resp = client.post("/api/v1/analyses", json=payload)
    assert resp.status_code == expected_status, resp.text
    return resp.json()["data"]["taskId"]


def wait_task(client: TestClient, task_id: str, timeout: float = 30.0, until: set[str] | None = None) -> dict[str, Any]:
    terminal = until or {"COMPLETED", "FAILED", "CANCELLED", "WAITING_CLARIFICATION"}
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        resp = client.get(f"/api/v1/tasks/{task_id}")
        assert resp.status_code == 200, resp.text
        last = resp.json()["data"]
        if last["status"] in terminal:
            return last
        time.sleep(0.03)
    raise AssertionError(f"task {task_id} did not reach {terminal}, last={last}")


def task_events(client: TestClient, task_id: str, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """读取已结束任务的 SSE 流并解析为标准 envelope 列表。"""
    import json

    resp = client.get(f"/api/v1/tasks/{task_id}/events", headers=headers or {})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")
    events: list[dict[str, Any]] = []
    for block in resp.text.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        data_lines = [line[len("data: ") :] for line in block.split("\n") if line.startswith("data: ")]
        if not data_lines:
            continue
        events.append(json.loads("\n".join(data_lines)))
    return events
