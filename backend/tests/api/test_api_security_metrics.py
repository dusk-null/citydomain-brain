"""阶段 29：可选 API Key/角色、滑动窗口限流、基础 /metrics。"""

from __future__ import annotations

from tests.conftest import REGION_GEOMETRY_WGS84, make_client, make_settings


def test_metrics_public_when_auth_disabled_and_health_reports_security(client):
    health = client.get("/health").json()["data"]
    assert health["security"]["apiAuthEnabled"] is False and health["security"]["rateLimitPerMinute"] == 0
    metrics = client.get("/metrics").json()["data"]
    assert metrics["service"] == "citydomain-brain" and metrics["requestCount"] >= 1
    assert "statusCounts" in metrics and "topPaths" in metrics and "taskCount" not in metrics
    assert "tasks" in metrics["store"] and "events" in metrics["store"]
    prom = client.get("/metrics/prometheus")
    assert prom.status_code == 200 and prom.headers["content-type"].startswith("text/plain")
    assert "citydomain_requests_total" in prom.text and "citydomain_auth_failures_total" in prom.text and "# TYPE citydomain_uptime_seconds gauge" in prom.text


def test_optional_api_auth_roles_read_write_admin():
    settings = make_settings(
        api_auth_enabled=True,
        api_read_token="read-test-token",
        api_write_token="write-test-token",
        api_admin_token="admin-test-token",
        rate_limit_per_minute=0,
    )
    with make_client(settings) as c:
        assert c.get("/health").status_code == 200  # health 免认证
        missing = c.get("/api/v1/agent/skills")
        assert missing.status_code == 401 and missing.json()["code"] == "AUTH_REQUIRED"
        bad = c.get("/api/v1/agent/skills", headers={"Authorization": "Bearer wrong-token"})
        assert bad.status_code == 401 and bad.json()["code"] == "AUTH_REQUIRED"
        # read 角色可以 GET（X-API-Key 与 Bearer 都支持）
        assert c.get("/api/v1/agent/skills", headers={"X-API-Key": "read-test-token"}).status_code == 200
        body = {"geometry": REGION_GEOMETRY_WGS84, "coordinateSystem": "WGS84"}
        forbidden = c.post("/api/v1/regions/drawing", json=body, headers={"Authorization": "Bearer read-test-token"})
        assert forbidden.status_code == 403 and forbidden.json()["code"] == "FORBIDDEN_ROLE"
        assert forbidden.json()["details"]["requiredRole"] == "write"
        # write 角色可以 POST 区域绘制
        allowed = c.post("/api/v1/regions/drawing", json=body, headers={"Authorization": "Bearer write-test-token"})
        assert allowed.status_code == 200, allowed.text
        # /metrics 仅 admin 可读；write 被拒绝
        metrics_forbidden = c.get("/metrics", headers={"Authorization": "Bearer write-test-token"})
        assert metrics_forbidden.status_code == 403 and metrics_forbidden.json()["details"]["requiredRole"] == "admin"
        metrics_ok = c.get("/metrics", headers={"Authorization": "Bearer admin-test-token"})
        assert metrics_ok.status_code == 200
        prom_forbidden = c.get("/metrics/prometheus", headers={"Authorization": "Bearer write-test-token"})
        assert prom_forbidden.status_code == 403 and prom_forbidden.json()["details"]["requiredRole"] == "admin"
        prom_ok = c.get("/metrics/prometheus", headers={"Authorization": "Bearer admin-test-token"})
        assert prom_ok.status_code == 200 and "citydomain_requests_by_status_total" in prom_ok.text
        data = metrics_ok.json()["data"]
        assert data["requestCount"] >= 4 and data["authFailures"] >= 1
        # admin token 同时拥有 write 权限
        allowed_admin = c.post("/api/v1/regions/drawing", json=body, headers={"X-API-Key": "admin-test-token"})
        assert allowed_admin.status_code == 200


def test_sliding_window_rate_limit_returns_429_with_retry_after_and_health_exempt():
    settings = make_settings(rate_limit_per_minute=3, api_auth_enabled=False)
    with make_client(settings) as c:
        for _ in range(3):
            assert c.get("/api/v1/agent/skills").status_code == 200
        limited = c.get("/api/v1/agent/skills")
        assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"
        assert limited.json()["details"]["limitPerMinute"] == 3 and limited.json()["details"]["retryAfterSeconds"] >= 1
        assert int(limited.headers["Retry-After"]) >= 1
        # health 不受限流影响
        assert c.get("/health").status_code == 200
