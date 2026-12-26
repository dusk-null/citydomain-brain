"""任务用例：创建、查询、取消、澄清恢复、结果/候选/图层访问。"""

from __future__ import annotations

import copy
import logging
import uuid
from typing import Any

from app.application.layer_builder import REMOVED_LAYER_IDS
from app.application.ports import EventPublisherPort, TaskStorePort
from app.core.exceptions import AppError
from app.domain.enums import TERMINAL_STATUSES, DataMode, TaskStatus, can_transition
from app.domain.events import utc_now_iso
from app.domain.task import ClarificationFieldModel, ClarificationState, TaskRecord

logger = logging.getLogger(__name__)


def _task_param(task: TaskRecord, name: str) -> tuple[Any, str | None]:
    raw = (task.parameters or {}).get(name)
    if isinstance(raw, dict):
        value = raw.get("effectiveValue", raw.get("value"))
        source = raw.get("source")
    elif raw is not None:
        value = getattr(raw, "effectiveValue", getattr(raw, "value", None))
        source = getattr(raw, "source", None)
    else:
        value = None
        source = None
    return value, (getattr(source, "value", source) if source is not None else None)


class TaskService:
    def __init__(
        self,
        settings: Any,
        store: TaskStorePort,
        applications: Any,
        publisher: EventPublisherPort,
    ) -> None:
        self.settings = settings
        self.store = store
        self.applications = applications
        self.publisher = publisher
        self.executor: Any = None  # 容器初始化后注入，避免循环依赖
        # User-facing history is ephemeral: only analyses created in this process/run
        # (and, for the UI, the current browser conversation) are listed.
        self._history_epoch = utc_now_iso()

    # ---------------------------------------------------------------- create
    def create_task(
        self,
        *,
        session_id: str | None,
        region_id: str,
        application_type: str,
        user_prompt: str,
        analysis_config: dict[str, Any],
        data_mode: str | None,
        parsed_parameters: dict[str, Any] | None = None,
        auto_parameters: dict[str, Any] | None = None,
    ) -> TaskRecord:
        region = self.store.get_region(region_id)
        if region is None:
            raise AppError("REGION_NOT_FOUND", f"区域不存在或已过期：{region_id}", {"regionId": region_id}, 404)
        strategy = self.applications.get(application_type)
        explicit: dict[str, Any] = {}
        for name, item in (analysis_config or {}).items():
            if isinstance(item, dict):
                explicit[name] = item.get("value")
            else:
                explicit[name] = item
        errors = strategy.validate_explicit(explicit)
        if errors:
            raise AppError(
                "ANALYSIS_CONFIG_INVALID",
                "analysisConfig 存在非法参数：" + "；".join(f"{k}: {v}" for k, v in errors.items()),
                {"errors": errors},
                status_code=422,
            )
        # 由 /agent/parse 解析并在对话中确认过的 LLM_PARSED 参数（纯值）。
        # 只接受已知参数名；值的合法性交给 resolve_parameters（非法解析值 → NEEDS_CONFIRMATION 澄清，不会被静默覆盖）。
        parsed: dict[str, Any] = {name: value for name, value in (parsed_parameters or {}).items() if value is not None}
        known_names = {spec.name for spec in strategy.parameter_specs()}
        unknown = sorted(set(parsed) - known_names)
        if unknown:
            raise AppError(
                "ANALYSIS_CONFIG_INVALID",
                "parsedParameters 含未知参数：" + "、".join(unknown),
                {"errors": {name: "未知参数" for name in unknown}},
                status_code=422,
            )
        # 阶段 17：系统按确定性规则自动评估的参数（AUTO_ESTIMATED，如未指定新增数量时的面积配额法）。
        # 只接受已知参数名；优先级低于 USER_EXPLICIT/LLM_PARSED，高于 APPLICATION_DEFAULT。
        auto: dict[str, Any] = {name: value for name, value in (auto_parameters or {}).items() if value is not None}
        unknown_auto = sorted(set(auto) - known_names)
        if unknown_auto:
            raise AppError(
                "ANALYSIS_CONFIG_INVALID",
                "autoParameters 含未知参数：" + "、".join(unknown_auto),
                {"errors": {name: "未知参数" for name in unknown_auto}},
                status_code=422,
            )
        mode_raw = (data_mode or self.settings.data_mode or "REAL").strip().upper()
        if mode_raw not in {m.value for m in DataMode}:
            raise AppError("INVALID_REQUEST", f"不支持的数据模式：{data_mode}", {"supported": ["REAL", "MOCK"]}, 400)
        mode = DataMode(mode_raw)
        task_id = f"task_{uuid.uuid4().hex[:16]}"
        thread_id = f"thread_{uuid.uuid4().hex[:16]}"
        session = (session_id or "").strip() or f"session_{uuid.uuid4().hex[:12]}"
        task = TaskRecord(
            taskId=task_id,
            sessionId=session,
            threadId=thread_id,
            status=TaskStatus.QUEUED,
            applicationType=strategy.applicationType,
            regionId=region_id,
            userPrompt=user_prompt or "",
            requestedDataMode=mode,
            currentStage="QUEUED",
        )
        self.store.create_task(task, explicit, parsed, auto)
        if self.executor is not None:
            self.executor.submit(task_id)
        # 返回创建时的 QUEUED 快照（后台线程可能已迅速进入 RUNNING，但 POST 契约示例为 QUEUED）
        return task.model_copy(deep=True)

    # ------------------------------------------------------------------ read
    def require_task(self, task_id: str) -> TaskRecord:
        task = self.store.get_task(task_id)
        if task is None:
            raise AppError("TASK_NOT_FOUND", f"任务不存在或已过期：{task_id}", {"taskId": task_id}, 404)
        return task

    def list_task_history(self, *, limit: int = 20, offset: int = 0, session_id: str | None = None) -> dict[str, Any]:
        """Ephemeral history: only tasks from this backend run and optionally one browser session."""
        epoch = self._history_epoch
        all_tasks = [
            item
            for item in self.store.list_tasks()
            if (item.createdAt or "") >= epoch and (not session_id or item.sessionId == session_id)
        ]
        all_tasks.sort(key=lambda item: item.createdAt or "", reverse=True)
        total = len(all_tasks)
        items: list[dict[str, Any]] = []
        for task in all_tasks[offset : offset + limit]:
            region = self.store.get_region(task.regionId)
            result = self.store.get_result(task.taskId) if task.status == TaskStatus.COMPLETED else None
            metrics = (result or {}).get("metrics") or {}
            coverage = metrics.get("coverage") or {}
            demand = metrics.get("demandProxy") or {}
            walking = metrics.get("walkingAccessibility") or {}
            region_type_raw = getattr(region, "regionType", "")
            region_type = str(getattr(region_type_raw, "value", region_type_raw) or "")
            region_name = (
                (getattr(region, "name", None) or getattr(region, "formattedAddress", None))
                if region is not None
                else None
            )
            if not region_name:
                region_name = "地图绘制区域" if region_type == "USER_DRAWING" else "所选分析区域"

            requested_count, count_source = _task_param(task, "newFacilityCount")
            threshold, _threshold_source = _task_param(task, "serviceThresholdMeters")
            prompt = (task.userPrompt or "").strip()
            display_prompt = prompt if prompt and prompt != "使用当前选中的区域" else f"分析{region_name}的药店情况"
            error_code = None
            error_message = None
            if task.error is not None:
                error_code = getattr(task.error, "code", None) or (task.error.get("code") if isinstance(task.error, dict) else None)
                error_message = getattr(task.error, "message", None) or (task.error.get("message") if isinstance(task.error, dict) else None)
            effective_mode = task.effectiveDataMode.value if task.effectiveDataMode is not None else None
            items.append(
                {
                    "taskId": task.taskId,
                    "sessionId": task.sessionId,
                    "status": task.status.value,
                    "applicationType": task.applicationType,
                    "createdAt": task.createdAt,
                    "finishedAt": task.finishedAt,
                    "requestedDataMode": task.requestedDataMode.value,
                    "effectiveDataMode": effective_mode,
                    "regionId": task.regionId,
                    "regionName": region_name,
                    "regionType": region_type,
                    "regionGeometryType": getattr(region, "geometryType", None),
                    "regionAreaSquareMeters": getattr(region, "areaSquareMeters", None),
                    "regionVertexCount": getattr(region, "vertexCount", None),
                    "userPrompt": prompt,
                    "displayPrompt": display_prompt,
                    "requestedNewFacilityCount": requested_count,
                    "requestedNewFacilityCountSource": count_source,
                    "serviceThresholdMeters": threshold,
                    "suggestedFacilityCount": (result or {}).get("suggestedFacilityCount"),
                    "suggestedFacilityCountSource": (result or {}).get("suggestedFacilityCountSource"),
                    "candidateCount": (result or {}).get("candidateCount"),
                    "selectedFacilityCount": (result or {}).get("selectedFacilityCount"),
                    "areaCoverageRatio": coverage.get("areaCoverageRatio"),
                    "demandBaselineCoverageRatio": demand.get("baselineCoverageRatio"),
                    "walkingBaselineCoverageRatio": walking.get("baselineNetworkCoverageRatio"),
                    "hasResult": result is not None,
                    "errorCode": error_code,
                    "errorMessage": error_message,
                }
            )
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_task(self, task_id: str) -> TaskRecord:
        return self.require_task(task_id)

    def get_task_if_exists(self, task_id: str) -> TaskRecord | None:
        """供 SSE 轮询等协议层查询任务当前快照；不存在时返回 None 而不抛业务异常。"""
        return self.store.get_task(task_id)

    # ---------------------------------------------------------- SSE protocol support
    def event_index(self, task_id: str, last_event_id: str | None) -> int:
        self.require_task(task_id)
        return self.store.event_index(task_id, last_event_id)

    def get_events(self, task_id: str) -> list[Any]:
        return self.store.get_events(task_id)

    # ---------------------------------------------------------------- cancel
    def retry_task(self, task_id: str) -> TaskRecord:
        """阶段 24：Agent 行动工具——仅允许重试 FAILED/CANCELLED 任务。

        保留原任务 ID、配置、区域与审计；清理旧运行输出（事件/结果/候选/图层）后重新排队执行。
        """
        with self.store.lock:
            task = self.require_task(task_id)
            if task.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                raise AppError(
                    "TASK_NOT_RETRYABLE",
                    "仅 FAILED/CANCELLED 任务可以重试；运行中、等待澄清或已完成任务不重复执行",
                    {"taskId": task_id, "status": task.status.value},
                    status_code=409,
                )
            updated = self.store.reset_task_for_retry(task_id)
            if updated is None:
                raise AppError(
                    "TASK_NOT_RETRYABLE",
                    "任务状态不允许重试",
                    {"taskId": task_id, "status": task.status.value},
                    status_code=409,
                )
        if self.executor is not None:
            self.executor.submit(task_id)
        return updated

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        with self.store.lock:
            task = self.store.get_task(task_id)
            if task is None:
                raise AppError("TASK_NOT_FOUND", f"任务不存在或已过期：{task_id}", {"taskId": task_id}, 404)
            if task.status in TERMINAL_STATUSES:
                raise AppError(
                    "TASK_NOT_CANCELLABLE",
                    "当前任务处于终态，无法取消",
                    {"taskId": task_id, "status": task.status.value},
                    status_code=409,
                )
            updated, previous = self.store.request_cancel(task_id)
            if updated is None:
                if previous is None:
                    raise AppError("TASK_NOT_FOUND", f"任务不存在或已过期：{task_id}", {"taskId": task_id}, 404)
                raise AppError(
                    "TASK_NOT_CANCELLABLE",
                    "当前任务处于终态，无法取消",
                    {"taskId": task_id, "status": previous.value},
                    status_code=409,
                )
            assert previous is not None
            self.publisher.publish(
                task_id,
                "task_cancelled",
                {
                    "previousStatus": previous.value,
                    "cancelledAt": updated.finishedAt,
                    "message": "任务已按协作式取消标志置为 CANCELLED；后台执行器将在下一个安全检查点停止，不再发布后续事件",
                },
            )
            return {"taskId": updated.taskId, "status": updated.status.value}

    # ---------------------------------------------------------- clarification
    def submit_clarification(self, task_id: str, answers: dict[str, Any]) -> TaskRecord:
        if not isinstance(answers, dict) or not answers:
            raise AppError("INVALID_REQUEST", "answers 必须是非空对象", status_code=400)
        with self.store.lock:
            task = self.require_task(task_id)
            if task.status != TaskStatus.WAITING_CLARIFICATION or task.clarification is None:
                raise AppError(
                    "CLARIFICATION_NOT_REQUIRED",
                    "当前任务不处于等待澄清状态，或尚未请求澄清",
                    {"taskId": task_id, "status": task.status.value},
                    status_code=409,
                )
            strategy = self.applications.get(task.applicationType)
            merged = dict(self.store.get_explicit_config(task_id))
            merged.update(answers)
            errors = strategy.validate_explicit(merged)
            if errors:
                raise AppError(
                    "ANALYSIS_CONFIG_INVALID",
                    "澄清答案不合法：" + "；".join(f"{k}: {v}" for k, v in errors.items()),
                    {"errors": errors},
                    status_code=422,
                )
            resolution = strategy.resolve(merged, {})
            if resolution.clarifications:
                raise AppError(
                    "ANALYSIS_CONFIG_INVALID",
                    "澄清信息仍不完整",
                    {"missing": [c.parameterName for c in resolution.clarifications]},
                    status_code=422,
                )
            if not can_transition(task.status, TaskStatus.QUEUED):
                raise AppError("TASK_NOT_CANCELLABLE", "当前任务状态不允许恢复", {"status": task.status.value}, 409)
            self.store.set_explicit_config(task_id, merged)

            def mutate(t: TaskRecord) -> None:
                t.status = TaskStatus.QUEUED
                t.currentStage = "QUEUED"
                t.progress = None
                t.clarification = None
                t.error = None
                t.effectiveDataMode = None
                t.dataModeFallback = None
                t.warnings = []
                t.finishedAt = None

            updated = self.store.update_task(task_id, mutate)
        if self.executor is not None:
            self.executor.submit(task_id)
        return updated

    # ---------------------------------------------------------------- result
    def _require_ready(self, task_id: str, kind: str, value: Any) -> Any:
        task = self.require_task(task_id)
        if value is None:
            details: dict[str, Any] = {
                "taskId": task_id,
                "status": task.status.value,
                "currentStage": task.currentStage,
            }
            if task.error is not None:
                details["error"] = task.error.model_dump(mode="json")
            raise AppError("RESULT_NOT_READY", f"{kind}尚未就绪（任务状态：{task.status.value}）", details, status_code=409)
        return value

    def get_result(self, task_id: str) -> dict[str, Any]:
        result = self.store.get_result(task_id)
        return self._require_ready(task_id, "任务结果", result)

    def get_candidates(self, task_id: str) -> dict[str, Any]:
        payload = self.store.get_candidates(task_id)
        return self._require_ready(task_id, "候选点", payload)

    def get_audit_log(self, task_id: str) -> dict[str, Any]:
        """任务审计日志（只追加）：LLM 原始输出/模型参数/token/校验与回退记录。"""
        self.require_task(task_id)
        entries = self.store.get_audit_log(task_id)
        return {"taskId": task_id, "entries": entries, "count": len(entries)}

    def export_report(self, task_id: str, fmt: str | None = "md") -> dict[str, Any]:
        """按格式导出任务报告（md/docx/pdf/json）；结果未就绪时抛 RESULT_NOT_READY。"""
        from app.application.report_export import export_task_report

        task = self.require_task(task_id)
        result = self.get_result(task_id)
        candidates = self.store.get_candidates(task_id)
        return export_task_report(task, result, fmt, candidates=candidates)

    def list_layers(self, task_id: str) -> dict[str, Any]:
        task = self.require_task(task_id)
        payloads = self.store.get_layer_payloads(task_id)
        items: list[dict[str, Any]] = []
        for layer_id, layer in payloads.items():
            if layer_id in REMOVED_LAYER_IDS:
                continue
            meta = {k: copy.deepcopy(v) for k, v in layer.items() if k != "geojson"}
            meta["url"] = f"/api/v1/tasks/{task_id}/layers/{layer_id}"
            items.append(meta)
        return {"taskId": task_id, "status": task.status.value, "items": items, "count": len(items)}

    def get_layer(self, task_id: str, layer_id: str) -> dict[str, Any]:
        self.require_task(task_id)
        layer = None if layer_id in REMOVED_LAYER_IDS else self.store.get_layer(task_id, layer_id)
        if layer is None:
            raise AppError(
                "LAYER_NOT_FOUND",
                f"图层不存在或尚未就绪：{layer_id}",
                {"taskId": task_id, "layerId": layer_id},
                status_code=404,
            )
        out = copy.deepcopy(layer)
        out["url"] = f"/api/v1/tasks/{task_id}/layers/{layer_id}"
        return out


__all__ = ["TaskService", "ClarificationFieldModel", "ClarificationState", "utc_now_iso"]
