"""健康检查、requestId 与统一响应结构测试。"""

from __future__ import annotations


def test_health_returns_basic_status_without_secrets(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    data = body["data"]
    assert data["status"] == "ok"
    assert data["version"]
    assert data["runtimeLimits"]["singleWorkerOnly"] is True
    assert data["runtimeLimits"]["restartLosesTasks"] is True
    assert data["runtimeLimits"]["networkCoverageEnabled"] is False
    assert isinstance(data["capabilities"]["amapConfigured"], bool)
    # 不泄露密钥字符串
    text = r.text.lower()
    assert "api_key" not in text or "configured" in text
    assert "amap_web_service_key" not in text
    assert body["requestId"].startswith("req_")
    assert r.headers["X-Request-Id"] == body["requestId"]


def test_ping_envelope(client):
    r = client.get("/api/v1/ping")
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["pong"] is True
    assert body["requestId"]


def test_request_id_echo_and_generation(client):
    r = client.get("/health", headers={"X-Request-Id": "req_custom-123"})
    assert r.headers["X-Request-Id"] == "req_custom-123"
    assert r.json()["requestId"] == "req_custom-123"
    r2 = client.get("/health")
    assert r2.headers["X-Request-Id"].startswith("req_")
    assert r2.headers["X-Request-Id"] != r.headers["X-Request-Id"]


def test_unknown_route_returns_unified_error(client):
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    body = r.json()
    assert body["success"] is False
    assert body["code"]
    assert body["message"]
    assert body["requestId"]
    assert r.headers["X-Request-Id"] == body["requestId"]


def test_validation_error_returns_invalid_request_envelope(client):
    r = client.post("/api/v1/regions/drawing", json={"coordinateSystem": "WGS84"})
    assert r.status_code == 422
    body = r.json()
    assert body["success"] is False
    assert body["code"] == "INVALID_REQUEST"
    assert body["details"]["errors"]
    assert body["requestId"]


def test_large_json_response_is_gzip_compressed(client):
    r = client.get("/openapi.json", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers.get("content-encoding") == "gzip"
    assert r.json()["info"]["title"]


def test_sse_stream_is_not_gzip_compressed(client):
    from tests.conftest import create_task, draw_region, wait_task

    region = draw_region(client)
    task_id = create_task(client, region)
    wait_task(client, task_id)
    r = client.get(f"/api/v1/tasks/{task_id}/events", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "content-encoding" not in r.headers
