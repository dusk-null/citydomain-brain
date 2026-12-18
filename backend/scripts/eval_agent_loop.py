"""阶段 23：Agent 自动评测（真实 LLM 金标集，默认 MOCK 数据模式避免外部地理数据依赖）。

用法（backend 目录）：
    .venv/Scripts/python.exe scripts/eval_agent_loop.py
    .venv/Scripts/python.exe scripts/eval_agent_loop.py --out eval/agent_loop_eval_report.json

- 读取 backend/eval/agent_loop_golden.json；
- 使用同一个进程内 TestClient（SQLite 关闭，避免污染生产库；数据模式 MOCK），
  对每个金标 case 调真实 /agent/chat，检查 parseSource、turnAudit.agentLoop 的工具调用轨迹、
  taskCreated/canConfirm/参数来源、无区域解析误报等；
- 需要真实 DeepSeek Key；没有 Key 时以 exit code 2 明确退出（不是 PASS）；
- 输出 JSON 报告 + 控制台表；passRate < --min-pass-rate 时 exit code 1。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
REGION_GEOMETRY_WGS84 = {
    "type": "Polygon",
    "coordinates": [[[113.92, 22.52], [113.95, 22.52], [113.95, 22.54], [113.92, 22.54], [113.92, 22.52]]],
}


def _api_data(resp):
    assert resp.status_code in (200, 202), f"HTTP {resp.status_code}: {resp.text[:800]}"
    payload = resp.json()
    assert payload.get("success") is True, payload
    return payload.get("data")


def _draw_region(client: TestClient) -> str:
    data = _api_data(client.post("/api/v1/regions/drawing", json={"geometry": REGION_GEOMETRY_WGS84, "coordinateSystem": "WGS84"}))
    return data["regionId"]


def _wait_task(client: TestClient, task_id: str, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        last = _api_data(client.get(f"/api/v1/tasks/{task_id}"))
        if last.get("status") in ("COMPLETED", "FAILED", "CANCELLED", "WAITING_CLARIFICATION"):
            return last
        time.sleep(0.05)
    return last


def _create_completed_task(client: TestClient, region_id: str) -> str:
    data = _api_data(
        client.post(
            "/api/v1/analyses",
            json={
                "region": {"regionId": region_id},
                "applicationType": "PHARMACY",
                "userPrompt": "Agent 自动评测基准任务：分析当前区域药店覆盖，推荐 2 家，半径 800 米",
                "dataMode": "MOCK",
                "analysisConfig": {
                    "newFacilityCount": {"value": 2, "source": "USER_EXPLICIT"},
                    "serviceThresholdMeters": {"value": 800, "source": "USER_EXPLICIT"},
                },
            },
        )
    )
    task_id = data["taskId"]
    final = _wait_task(client, task_id)
    assert final.get("status") == "COMPLETED", f"setup task failed: {final.get('error')}"
    return task_id


def _check_case(data: dict[str, Any], case: dict[str, Any], task_final: dict[str, Any] | None) -> tuple[bool, list[dict[str, Any]]]:
    expect = case.get("expect") or {}
    trace = (data.get("turnAudit") or {}).get("agentLoop") or {}
    calls = trace.get("calls") or []
    tool_names = [str(c.get("tool")) for c in calls]
    checks: list[dict[str, Any]] = []

    def check(name: str, condition: bool, detail: Any = None) -> None:
        checks.append({"name": name, "passed": bool(condition), "detail": detail})

    if "parseSourceIn" in expect:
        check("parseSourceIn", data.get("parseSource") in expect["parseSourceIn"], data.get("parseSource"))
    if "parseSourceNot" in expect:
        check("parseSourceNot", data.get("parseSource") not in expect["parseSourceNot"], data.get("parseSource"))
    if expect.get("noRegionError"):
        check("noRegionError", data.get("regionError") is None, data.get("regionError"))
    if expect.get("noTask"):
        check("noTask", data.get("taskCreated") is None, data.get("taskCreated"))
    if "taskCreated" in expect:
        made = data.get("taskCreated") is not None
        check("taskCreated", made == bool(expect["taskCreated"]), data.get("taskCreated", {}).get("taskId") if made else None)
    if expect.get("taskCompleted") and task_final is not None:
        check("taskCompleted", task_final.get("status") == "COMPLETED", task_final.get("status"))
    if "canConfirm" in expect:
        check("canConfirm", bool(data.get("canConfirm")) == bool(expect["canConfirm"]), data.get("canConfirm"))
    if "autoCountSource" in expect:
        actual = ((data.get("parameters") or {}).get("newFacilityCount") or {}).get("source")
        check("autoCountSource", actual == expect["autoCountSource"], actual)
    if "toolsInclude" in expect:
        check("toolsInclude", all(name in tool_names for name in expect["toolsInclude"]), tool_names)
    if "toolsAny" in expect:
        check("toolsAny", any(name in tool_names for name in expect["toolsAny"]), tool_names)
    if "minToolCalls" in expect:
        check("minToolCalls", int(trace.get("toolCalls") or 0) >= int(expect["minToolCalls"]), trace.get("toolCalls"))
    if "maxToolCalls" in expect:
        check("maxToolCalls", int(trace.get("toolCalls") or 0) <= int(expect["maxToolCalls"]), trace.get("toolCalls"))
    if "verificationStatusIn" in expect:
        actual_verification = (trace.get("verification") or {}).get("status")
        check("verificationStatusIn", actual_verification in expect["verificationStatusIn"], actual_verification)
    if expect.get("replyNonEmpty"):
        check("replyNonEmpty", bool(str(data.get("reply") or "").strip()), str(data.get("reply") or "")[:160])
    if "replyIncludesAny" in expect:
        reply = str(data.get("reply") or "")
        check("replyIncludesAny", any(term in reply for term in expect["replyIncludesAny"]), reply[:160])
    # 工具调用全部成功（执行失败应体现在结果中；有失败工具即不通过）
    failed = [c for c in calls if c.get("status") != "SUCCESS"]
    if calls:
        check("toolCallsAllSuccess", not failed, [{"tool": c.get("tool"), "status": c.get("status"), "error": c.get("error")} for c in failed])
    return all(item["passed"] for item in checks), checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(BACKEND_DIR / "eval" / "agent_loop_golden.json"))
    parser.add_argument("--out", default=str(BACKEND_DIR / "eval" / "agent_loop_eval_report.json"))
    parser.add_argument("--min-pass-rate", type=float, default=0.8)
    args = parser.parse_args()

    settings = Settings(_env_file=BACKEND_DIR / ".env")
    if not (settings.agent_llm_enabled and settings.deepseek_api_key):
        print("SKIP: 未配置真实 DeepSeek（AGENT_LLM_ENABLED / DEEPSEEK_API_KEY），无法评测真实 LLM Agent 工具循环")
        return 2
    # 评测使用内存会话存储 + MOCK 数据模式（只评测 Agent 路由/工具循环，不消耗高德/OSM 配额，不污染生产 SQLite）
    eval_settings = settings.model_copy(update={"database_url": "", "data_mode": "MOCK", "task_max_workers": 1, "agent_loop_enabled": True})
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))["cases"]
    report: dict[str, Any] = {"version": "1.0.0", "model": eval_settings.deepseek_model, "cases": [], "summary": {}}
    passed = 0
    started = time.time()
    app = create_app(eval_settings)
    with TestClient(app) as client:
        base_region_id = _draw_region(client)
        for case in cases:
            sid = f"eval_loop_{case['id']}_{int(time.time() * 1000)}"
            body: dict[str, Any] = {"sessionId": sid, "message": case["prompt"], "dataMode": "MOCK"}
            if case.get("userId"):
                body["userId"] = case["userId"]
            setup = case.get("setup")
            if setup in ("draft_region", "completed_task", "two_completed_tasks"):
                body["currentRegionId"] = base_region_id
            if setup == "completed_task":
                _create_completed_task(client, base_region_id)
            elif setup == "two_completed_tasks":
                _create_completed_task(client, base_region_id)
                _create_completed_task(client, base_region_id)
            started_case = time.perf_counter()
            try:
                resp = client.post("/api/v1/agent/chat", json=body)
                data = _api_data(resp)
                task_final = None
                if data.get("taskCreated") and (case.get("expect") or {}).get("taskCompleted"):
                    task_final = _wait_task(client, data["taskCreated"]["taskId"], timeout=30)
                okay, checks = _check_case(data, case, task_final)
            except Exception as exc:  # noqa: BLE001 - 单个 case 异常记录下来，不中止整个评测
                data = {}
                okay, checks, task_final = False, [{"name": "execution", "passed": False, "detail": f"{type(exc).__name__}: {exc}"}], None
            elapsed_ms = round((time.perf_counter() - started_case) * 1000.0, 1)
            if okay:
                passed += 1
            trace = (data.get("turnAudit") or {}).get("agentLoop") or {}
            item = {
                "id": case["id"],
                "passed": okay,
                "elapsedMs": elapsed_ms,
                "parseSource": data.get("parseSource"),
                "replyPreview": str(data.get("reply") or "")[:300],
                "taskCreated": (data.get("taskCreated") or {}).get("taskId"),
                "taskStatus": task_final.get("status") if task_final else None,
                "toolCalls": trace.get("toolCalls"),
                "tools": [c.get("tool") for c in (trace.get("calls") or [])],
                "verificationStatus": (trace.get("verification") or {}).get("status"),
                "reflections": trace.get("reflections"),
                "securityFlags": [flag for call in (trace.get("calls") or []) for flag in (call.get("securityFlags") or [])],
                "checks": checks,
            }
            report["cases"].append(item)
            print(f"[{'PASS' if okay else 'FAIL'}] {case['id']} parseSource={item['parseSource']} tools={item['tools']} elapsed={elapsed_ms}ms")
            if not okay:
                for c in checks:
                    if not c["passed"]:
                        print("    ->", c["name"], "expected", (case.get("expect") or {}).get(c["name"]), "actual", c["detail"])
        total = len(cases)
        report["summary"] = {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "passRate": round(passed / total, 4) if total else 0.0,
            "elapsedSeconds": round(time.time() - started, 2),
            "minPassRate": args.min_pass_rate,
            "evalDataMode": "MOCK",
            "note": "本评测只衡量 Agent 路由/工具调用循环/安全披露，不代表 GIS 结果真实数据质量；真实数据由 E2E 单独验证。",
        }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False))
    print("report:", out_path)
    return 0 if report["summary"]["passRate"] >= args.min_pass_rate else 1


if __name__ == "__main__":
    raise SystemExit(main())
