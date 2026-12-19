"""Agent 工具所需的只读/记忆 Application 用例。

Agent 不再直接读取 TaskStore/SqliteStore；查询、结果摘要、What-if 对比、审计摘要与
长期偏好均由本服务通过 Application 端口暴露给 Agent Tools。
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.application.ports import AgentSessionStorePort, TaskStorePort
from app.domain.events import utc_now_iso


def params_compact(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    for name, item in params.items():
        if isinstance(item, dict):
            out[name] = {
                "value": item.get("value"),
                "effectiveValue": item.get("effectiveValue"),
                "source": item.get("source"),
                "validationStatus": item.get("validationStatus"),
            }
        else:
            out[name] = item
    return out


class AgentQueryService:
    def __init__(self, *, task_store: TaskStorePort, session_store: AgentSessionStorePort) -> None:
        self.task_store = task_store
        self.session_store = session_store

    def task_compact(self, task: Any) -> dict[str, Any]:
        return {
            "taskId": task.taskId,
            "status": task.status.value,
            "currentStage": task.currentStage,
            "applicationType": task.applicationType,
            "regionId": task.regionId,
            "userPrompt": (task.userPrompt or "")[:500],
            "createdAt": task.createdAt,
            "updatedAt": task.updatedAt,
            "startedAt": task.startedAt,
            "finishedAt": task.finishedAt,
            "error": task.error.model_dump(mode="json") if task.error else None,
            "effectiveDataMode": task.effectiveDataMode.value if task.effectiveDataMode else None,
            "warnings": list(task.warnings or [])[:10],
        }

    def get_task(self, task_id: str):
        return self.task_store.get_task(task_id)

    def get_result(self, task_id: str) -> dict[str, Any] | None:
        return self.task_store.get_result(task_id)

    def task_exists(self, task_id: str) -> bool:
        return self.task_store.get_task(task_id) is not None

    def list_recent_tasks(self, limit: int = 5) -> dict[str, Any]:
        tasks = self.task_store.list_tasks()
        tasks = sorted(tasks, key=lambda t: t.createdAt or "", reverse=True)[: max(1, min(int(limit), 20))]
        return {"ok": True, "count": len(tasks), "tasks": [self.task_compact(t) for t in tasks]}

    def get_task_status(self, task_id: str) -> dict[str, Any]:
        task = self.task_store.get_task(task_id)
        if task is None:
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": f"任务不存在：{task_id}"}
        result = self.task_store.get_result(task_id)
        candidate = self.task_store.get_candidates(task_id)
        events = self.task_store.get_events(task_id)
        return {
            "ok": True,
            **self.task_compact(task),
            "resultReady": result is not None,
            "candidatesReady": candidate is not None,
            "eventCount": len(events),
            "lastEventType": events[-1].eventType if events else None,
        }

    def result_summary(self, task_id: str) -> dict[str, Any]:
        task = self.task_store.get_task(task_id)
        if task is None:
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": f"任务不存在：{task_id}"}
        result = self.task_store.get_result(task_id)
        if result is None:
            return {
                "ok": False,
                "error": "RESULT_NOT_READY",
                "taskId": task_id,
                "status": task.status.value,
                "currentStage": task.currentStage,
                "message": "任务结果尚未就绪；请先用 get_task_status 查看状态，不要编造结果。",
            }
        metrics = result.get("metrics") or {}
        optimization = result.get("optimization") or metrics.get("optimization") or {}
        coverage = metrics.get("coverage") or {}
        region = result.get("region") or {}
        dm = result.get("dataMode") or {}
        datasets = []
        for ds in result.get("datasets") or []:
            if isinstance(ds, dict):
                datasets.append(
                    {
                        "datasetType": ds.get("datasetType"),
                        "provider": ds.get("provider"),
                        "featureCount": ds.get("featureCount"),
                        "dataMode": ds.get("dataMode"),
                        "qualityStatus": ds.get("qualityStatus"),
                    }
                )
        summary_text = str(result.get("summary") or "")
        return {
            "ok": True,
            "taskId": task_id,
            "status": task.status.value,
            "applicationType": result.get("applicationType"),
            "summary": summary_text[:6000],
            "region": {
                "regionId": region.get("regionId"),
                "name": region.get("name") or region.get("formattedAddress"),
                "formattedAddress": region.get("formattedAddress"),
                "regionType": region.get("regionType"),
                "areaSquareMeters": region.get("areaSquareMeters"),
                "radiusMeters": region.get("radiusMeters"),
                "city": region.get("city"),
            },
            "parameters": params_compact(result.get("parameters")),
            "dataMode": dm,
            "coverage": coverage,
            "networkAccessibility": metrics.get("networkAccessibility") or {"available": False, "status": "NOT_AVAILABLE"},
            "optimization": {
                "status": optimization.get("status") or result.get("optimization", {}).get("status"),
                "hasSolution": optimization.get("hasSolution"),
                "objectiveValue": optimization.get("objectiveValue"),
                "selectedCandidateIds": optimization.get("selectedCandidateIds") or result.get("selectedCandidateIds"),
                "selectedCount": optimization.get("selectedCount"),
                "k": optimization.get("k"),
                "gap": optimization.get("gap"),
                "message": optimization.get("message"),
            },
            "whatIf": result.get("whatIf") or [],
            "datasets": datasets,
            "limitations": list(result.get("limitations") or [])[:12],
            "warnings": list(task.warnings or [])[:12],
        }

    def compare_tasks(self, task_ids: list[str]) -> dict[str, Any]:
        if not isinstance(task_ids, list) or not (2 <= len(task_ids) <= 5):
            return {"ok": False, "error": "INVALID_ARGUMENT", "message": "task_ids 需要 2–5 个任务 ID"}
        items: list[dict[str, Any]] = []
        for task_id in task_ids:
            item = self.result_summary(str(task_id))
            if not item.get("ok"):
                items.append({"taskId": task_id, "ok": False, "error": item.get("error"), "status": item.get("status")})
                continue
            cov = item.get("coverage") or {}
            net = item.get("networkAccessibility") or {}
            opt = item.get("optimization") or {}
            region = item.get("region") or {}
            params = item.get("parameters") or {}
            count = params.get("newFacilityCount", {}).get("effectiveValue") if isinstance(params.get("newFacilityCount"), dict) else None
            radius = params.get("serviceThresholdMeters", {}).get("effectiveValue") if isinstance(params.get("serviceThresholdMeters"), dict) else None
            items.append(
                {
                    "taskId": item["taskId"],
                    "ok": True,
                    "status": item["status"],
                    "regionName": region.get("name") or region.get("formattedAddress"),
                    "areaKm2": round(float(region.get("areaSquareMeters") or 0.0) / 1_000_000.0, 4),
                    "newFacilityCount": count,
                    "serviceThresholdMeters": radius,
                    "dataMode": (item.get("dataMode") or {}).get("effectiveDataMode") or (item.get("dataMode") or {}).get("requestedDataMode"),
                    "facilityCount": cov.get("facilityCount"),
                    "areaCoverageRatio": cov.get("areaCoverageRatio"),
                    "networkAccessAvailable": net.get("available"),
                    "baselineNetworkCoverageRatio": net.get("baselineNetworkCoverageRatio"),
                    "selectedNetworkCoverageRatio": net.get("selectedNetworkCoverageRatio"),
                    "optimizationStatus": opt.get("status"),
                    "optimizationHasSolution": opt.get("hasSolution"),
                    "selectedCandidateIds": opt.get("selectedCandidateIds"),
                    "objectiveValue": opt.get("objectiveValue"),
                }
            )
        return {"ok": True, "count": len(items), "tasks": items, "note": "对比来自已持久化任务结果；不同区域/参数/数据模式的任务不能直接当作同一实验比较，请向用户披露差异。"}

    def compare_what_if(self, task_id: str) -> dict[str, Any]:
        item = self.result_summary(task_id)
        if not item.get("ok"):
            return item
        scenarios = []
        for s in item.get("whatIf") or []:
            if isinstance(s, dict):
                scenarios.append(
                    {
                        "facilityCount": s.get("facilityCount"),
                        "selectedCount": s.get("selectedCount"),
                        "selectedCandidateIds": s.get("selectedCandidateIds"),
                        "status": s.get("status"),
                        "hasSolution": s.get("hasSolution"),
                        "objectiveValue": s.get("objectiveValue"),
                        "newlyCoveredWeight": s.get("newlyCoveredWeight"),
                        "baselineCoveredWeight": s.get("baselineCoveredWeight"),
                        "totalDemandWeight": s.get("totalDemandWeight"),
                        "coverageRatioBefore": s.get("coverageRatioBefore"),
                        "coverageRatioAfter": s.get("coverageRatioAfter"),
                        "improvement": s.get("improvement"),
                        "solveTimeMs": s.get("solveTimeMs"),
                        "gap": s.get("gap"),
                    }
                )
        return {"ok": True, "taskId": task_id, "scenarios": scenarios, "count": len(scenarios), "basis": "同一任务持久化 What-if 场景（同一数据快照/候选集/代理需求权重）"}

    def audit_summary(self, task_id: str) -> dict[str, Any]:
        task = self.task_store.get_task(task_id)
        if task is None:
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": f"任务不存在：{task_id}"}
        entries = self.task_store.get_audit_log(task_id)
        kinds = Counter(str(e.get("kind") or "unknown") for e in entries)
        stages = Counter(str(e.get("stage") or "unknown") for e in entries)
        skill_calls = [
            {
                "stage": e.get("stage"),
                "skill": e.get("skill"),
                "status": e.get("status") or e.get("result", {}).get("status") if isinstance(e.get("result"), dict) else e.get("status"),
            }
            for e in entries
            if e.get("kind") == "skill_call"
        ]
        fallback_count = sum(1 for e in entries if e.get("fallbackUsed") or str(e.get("source") or "").upper() not in ("LLM", "RULE", ""))
        return {
            "ok": True,
            "taskId": task_id,
            "status": task.status.value,
            "count": len(entries),
            "kindCounts": dict(kinds),
            "stageCounts": dict(stages),
            "skillCalls": skill_calls[-30:],
            "llmFallbackOrNonLlmCount": fallback_count,
            "recent": [{"stage": e.get("stage"), "kind": e.get("kind"), "skill": e.get("skill"), "at": e.get("at")} for e in entries[-10:]],
            "note": "这是任务审计摘要（任务级）；Agent 工具循环 trace 在本次 turnAudit.agentLoop 中。",
        }

    def recall_preferences(self, memory_key: str) -> dict[str, Any]:
        memory = self.session_store.get_agent_memory(memory_key or "anonymous")
        return {"ok": True, "memoryKey": memory_key or "anonymous", "preferences": memory.get("preferences") or {}, "updatedAt": memory.get("updatedAt")}

    def save_preference(self, memory_key: str, key: str, value: str, note: str) -> dict[str, Any]:
        actual_key = (memory_key or "anonymous").strip() or "anonymous"
        now = utc_now_iso()
        pref = {"key": key.strip(), "value": value.strip(), "note": (note or "").strip(), "updatedAt": now}

        def mutate(memory: dict[str, Any]) -> None:
            preferences = dict(memory.get("preferences") or {})
            preferences[pref["key"]] = pref
            memory["preferences"] = preferences
            memory["updatedAt"] = now

        self.session_store.mutate_agent_memory(actual_key, mutate)
        return {
            "ok": True,
            "action": "remember_user_preference",
            "memoryKey": actual_key,
            "preference": pref,
            "message": "已保存到该用户的长期记忆；后续会话（同一 userId）会带出该偏好。不会自动覆盖用户本轮明确指定的参数。",
        }


__all__ = ["AgentQueryService", "params_compact"]
