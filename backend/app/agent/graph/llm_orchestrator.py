"""任务内节点级 LLM 自主编排（L4 任务侧增强）。

在确定性任务计划（``orchestrator.py``）之上，再让 LLM 在**真实决策点**决定任务内部 GIS 节点的执行：

- **下一步选择**：归一化后 ``detect_environment`` 与 ``select_algorithm`` 都合法，或延迟环境诊断到覆盖/优化之后；
  由 LLM 结合观测（设施数、覆盖率、候选数、警告）在合法后继中选择，可重排或跳过安全节点；
- **失败恢复**：``normalize_spatial_data`` 因数据源故障（DATA_PROVIDER_ERROR）失败时，LLM 可决定重试并切换数据源（如直接改用 OSM 备用真实源）；
- **数据源偏好**：任务规划阶段可选择 AUTO / OSM_FIRST / AMAP_ONLY（默认 AUTO，无明确理由时保持 AUTO）。

硬约束（代码强制，不靠模型自觉）：

1. 只能从 ``allowed_next_nodes`` 中选，节点必须满足 DAG 前驱约束，不能回退已完成节点，不能跳过记录/证据检查点；
2. 仅 ``run_optimization`` 在 ``newFacilityCount=0`` 时可被跳过；其余节点不允许被跳过；
3. 失败重试仅允许白名单节点、指定错误码、每节点最多 ``agent_task_orchestration_max_retries`` 次，且必须切换到不同数据源；
4. LLM 未配置 / 调用失败 / 输出非法时，一律回退 ``deterministic_next_node``，不阻断任务；
5. 所有决策写入 ``task_plan.orchestration.decisions``，偏离确定性路径的决策写入 ``revisions`` 并发布 ``task_plan_revised`` 事件。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.graph.orchestrator import next_node_after, record_revision
from app.domain.events import utc_now_iso

logger = logging.getLogger(__name__)

TASK_ORCHESTRATION_PROMPT_VERSION = "task_orchestration_v1.0.0"
TASK_ORCHESTRATION_TEMPERATURE = 0.0

# 管线顺序（与 orchestrator.PIPELINE_ORDER 一致；此处独立声明避免循环依赖顺序问题）
PIPELINE_ORDER: tuple[str, ...] = (
    "acquire_region_data",
    "normalize_spatial_data",
    "detect_environment",
    "select_algorithm",
    "run_coverage_analysis",
    "generate_candidates",
    "run_optimization",
    "build_evidence",
    "generate_explanation",
    "post_validate",
    "persist_result",
)

# 节点级 DAG 前驱约束：一个节点可执行当且仅当其前驱都已完成
PREREQUISITES: dict[str, frozenset[str]] = {
    "acquire_region_data": frozenset(),
    "normalize_spatial_data": frozenset({"acquire_region_data"}),
    "detect_environment": frozenset({"normalize_spatial_data"}),
    "select_algorithm": frozenset({"normalize_spatial_data"}),
    "run_coverage_analysis": frozenset({"select_algorithm"}),
    "generate_candidates": frozenset({"run_coverage_analysis"}),
    "run_optimization": frozenset({"generate_candidates"}),
    "build_evidence": frozenset({"detect_environment", "generate_candidates"}),
    "generate_explanation": frozenset({"build_evidence"}),
    "post_validate": frozenset({"generate_explanation"}),
    "persist_result": frozenset({"post_validate"}),
}

RETRYABLE_NODES: frozenset[str] = frozenset({"normalize_spatial_data"})
RETRYABLE_ERROR_CODES: frozenset[str] = frozenset({"DATA_PROVIDER_ERROR"})
SOURCE_PREFERENCES: frozenset[str] = frozenset({"AUTO", "AMAP", "OSM"})

_NEXT_SYSTEM_PROMPT = """你是“城域智脑 CityDomain Brain”的任务内 GIS 节点编排器。你只输出一个结构化决策，不执行工具、不编造数据。
任务执行图有固定 DAG 前驱约束；你只能在 allowedNextNodes 中选择 nextNode。
规则：
1. 默认优先选择 deterministicNextNode；只有当观测（设施数、覆盖率、候选数、警告）给出明确理由，才改选其他合法节点。
2. 只能在 allowedNextNodes 里选，不能编造节点名、不能选择已完成节点、不能跳过未出现在 allowedNextNodes 中的节点。
3. 跳过节点（例如 newFacilityCount=0 时跳过组合优化）必须在 allowedNextNodes 中确实没有该节点时才算合法；不要假设可以跳过任意节点。
4. 当 currentNode 为 orchestrate_plan 时可同时选择 sourcePreference：
   AUTO=默认（高德优先，无结果/失败自动切 OSM 备用真实源）；OSM=跳过高德直接用 OSM 备用真实源；AMAP=仅用高德不自动切备用。
   没有明确证据时选 AUTO，不要臆测数据源故障。
5. action 用 next 表示继续（含改选其他合法节点），用 skip 表示有意跳过了被越过的节点；失败恢复阶段才用 retry/fail。
6. reason 用中文简述依据（不超过 120 字），不要复述整段上下文。"""

_FAILURE_SYSTEM_PROMPT = """你是“城域智脑 CityDomain Brain”的任务内 GIS 节点失败恢复编排器。你只输出一个结构化决策。
任务节点抛出了可恢复错误（见 errorCode/errorMessage），你只能是：
- retry：重试当前节点，且必须给出与 currentSourcePreference 不同的 sourcePreference（例如从 AUTO/AMAP 改为 OSM，跳过高德直接用 OSM 备用真实源）；
- fail：不再重试，让任务以原始错误失败（保留可行动诊断）。
规则：只有在错误来自数据源故障（如 DATA_PROVIDER_ERROR）且切换备用真实源可能解决时才选 retry；无明确理由时选 fail，不要为了重试而重试。
reason 用中文简述依据（不超过 120 字）。"""


class TaskOrchestrationDecision(BaseModel):
    action: Literal["next", "skip", "retry", "fail"] = Field(default="next", description="决策动作")
    nextNode: str | None = Field(default=None, max_length=80, description="下一步节点名，必须是 allowedNextNodes 之一")
    sourcePreference: Literal["AUTO", "AMAP", "OSM"] | None = Field(
        default=None,
        description="数据源偏好：AUTO=高德优先失败自动切 OSM；OSM=直接用 OSM 备用真实源；AMAP=仅高德不切换",
    )
    reason: str = Field(default="", max_length=400, description="选择依据（简短中文）")


# --------------------------------------------------------------------------- DAG helpers


def _effective_k(state: dict[str, Any]) -> int | None:
    parameters = state.get("parameters") if isinstance(state, dict) else None
    if not isinstance(parameters, dict):
        return None
    entry = parameters.get("newFacilityCount")
    if not isinstance(entry, dict):
        return None
    value = entry.get("effectiveValue", entry.get("value"))
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def deterministic_next_node(current_node: str, state: dict[str, Any] | None = None) -> str | None:
    """确定性后继（原有规则：k=0 跳过组合优化），用于 LLM 回退与对比。"""
    state = state or {}
    if current_node == "orchestrate_plan":
        return "acquire_region_data"
    if current_node == "persist_result" or current_node not in PIPELINE_ORDER:
        return None
    return next_node_after(current_node, state)


def can_skip_node(node: str, state: dict[str, Any] | None = None) -> bool:
    """只有“仅分析现状（k=0）”允许跳过组合优化；其他节点不允许被跳过。"""
    if node == "run_optimization":
        return _effective_k(state or {}) == 0
    return False


def allowed_next_nodes(current_node: str, state: dict[str, Any] | None = None, completed_nodes: list[str] | None = None) -> list[str]:
    """按 DAG 前驱、已完成集合与跳过规则计算合法后继（按管线顺序）。"""
    state = state or {}
    done = {str(node) for node in (completed_nodes or [])}
    done.update(str(node) for node in (state.get("completed_nodes") or []))
    if current_node and current_node != "orchestrate_plan":
        done.add(current_node)
    if current_node == "orchestrate_plan":
        return ["acquire_region_data"]
    valid: list[str] = []
    for node in PIPELINE_ORDER:
        if node in done:
            continue
        if node == "run_optimization" and can_skip_node("run_optimization", state):
            # k=0：强制跳过组合优化（由 generate_candidates 补发跳过摘要）
            continue
        if not PREREQUISITES[node] <= done:
            continue
        if node == "build_evidence" and "run_optimization" not in done and not can_skip_node("run_optimization", state):
            continue
        valid.append(node)
    return valid


# --------------------------------------------------------------------------- orchestrator


class TaskOrchestrator:
    """任务内节点级 LLM 编排器；无 LLM 或输出非法时确定性回退。"""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.available = bool(
            getattr(settings, "agent_task_dynamic_orchestration", True)
            and getattr(settings, "agent_llm_enabled", False)
            and getattr(settings, "deepseek_api_key", "")
        )

    # ------------------------------------------------------------------ llm plumbing
    def _build_llm(self) -> Any:
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {
            "api_key": self.settings.deepseek_api_key,
            "base_url": self.settings.deepseek_base_url,
            "model": self.settings.deepseek_model,
            "temperature": TASK_ORCHESTRATION_TEMPERATURE,
            "timeout": min(float(getattr(self.settings, "deepseek_timeout_seconds", 45.0)), 20.0),
            "max_retries": 0,
        }
        seed = getattr(self.settings, "deepseek_seed", None)
        if seed is not None:
            kwargs["model_kwargs"] = {"seed": seed}
        return ChatOpenAI(**kwargs)

    @staticmethod
    def _usage_from_raw(raw_msg: Any) -> dict[str, Any]:
        if raw_msg is None:
            return {}
        usage = getattr(raw_msg, "usage_metadata", None)
        if isinstance(usage, dict) and usage:
            return {
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "total_tokens": int(usage.get("total_tokens", 0) or 0),
            }
        meta = getattr(raw_msg, "response_metadata", None)
        if isinstance(meta, dict):
            token_usage = meta.get("token_usage") or meta.get("usage")
            if isinstance(token_usage, dict) and token_usage:
                input_tokens = int(token_usage.get("prompt_tokens", token_usage.get("input_tokens", 0)) or 0)
                output_tokens = int(token_usage.get("completion_tokens", token_usage.get("output_tokens", 0)) or 0)
                return {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": int(token_usage.get("total_tokens", input_tokens + output_tokens) or 0),
                }
        return {}

    def _invoke_structured(self, system_prompt: str, payload: dict[str, Any]) -> tuple[TaskOrchestrationDecision, dict[str, Any]]:
        from langchain_core.messages import HumanMessage, SystemMessage

        llm = self._build_llm()
        if not hasattr(llm, "with_structured_output"):
            raise TypeError("LLM 不支持 with_structured_output")
        structured = llm.with_structured_output(TaskOrchestrationDecision, include_raw=True)
        raw = structured.invoke(
            [
                SystemMessage(content=system_prompt),
                HumanMessage(content=json.dumps(payload, ensure_ascii=False, default=str)),
            ]
        )
        parsed = raw.get("parsed") if isinstance(raw, dict) else raw
        raw_msg = raw.get("raw") if isinstance(raw, dict) else None
        if isinstance(parsed, dict):
            parsed = TaskOrchestrationDecision.model_validate(parsed)
        if not isinstance(parsed, TaskOrchestrationDecision):
            raise ValueError("结构化决策输出为空")
        return parsed, self._usage_from_raw(raw_msg)

    # ------------------------------------------------------------------ decision: next node
    def decide_next(
        self,
        *,
        current_node: str,
        allowed_next: list[str],
        deterministic_next: str | None,
        state: dict[str, Any],
        observations: dict[str, Any] | None = None,
        facility_label: str = "药店",
    ) -> dict[str, Any]:
        """在合法后继中选择下一步；仅在存在多个合法后继或需要选择数据源偏好时调用 LLM。"""
        decision: dict[str, Any] = {
            "action": "next",
            "nextNode": deterministic_next,
            "sourcePreference": "AUTO",
            "source": "DETERMINISTIC",
            "reason": "按确定性任务计划继续",
            "promptVersion": TASK_ORCHESTRATION_PROMPT_VERSION,
            "model": None,
            "tokenUsage": {},
            "fallbackReason": None,
            "elapsedMs": 0.0,
        }
        if deterministic_next is None:
            decision["nextNode"] = allowed_next[0] if allowed_next else None
        data_mode = str(state.get("requested_data_mode") or "REAL").upper()
        ask_source = current_node == "orchestrate_plan" and data_mode != "MOCK"
        has_choice = len(allowed_next) > 1
        if not ask_source and not has_choice:
            return decision
        if not self.available:
            decision["fallbackReason"] = "LLM_DISABLED"
            return decision
        started = time.perf_counter()
        try:
            parameters = state.get("parameters") if isinstance(state.get("parameters"), dict) else {}
            threshold = (parameters.get("serviceThresholdMeters") or {}).get("effectiveValue") if isinstance(parameters.get("serviceThresholdMeters"), dict) else None
            k_value = _effective_k(state)
            completed = [n for n in PIPELINE_ORDER if n in ({*state.get("completed_nodes", []), current_node})]
            payload = {
                "phase": "AFTER_NODE",
                "currentNode": current_node,
                "task": {
                    "facilityLabel": facility_label,
                    "userGoal": str(state.get("user_prompt") or "")[:240],
                    "requestedDataMode": str(state.get("requested_data_mode") or "REAL"),
                    "effectiveDataMode": state.get("effective_data_mode"),
                    "newFacilityCount": k_value,
                    "serviceThresholdMeters": threshold,
                },
                "completedNodes": completed,
                "allowedNextNodes": list(allowed_next),
                "deterministicNextNode": deterministic_next,
                "observations": observations or {},
                "planRevisions": [
                    {"kind": item.get("kind"), "reason": str(item.get("reason") or "")[:120]}
                    for item in (state.get("task_plan") or {}).get("revisions", [])[-3:]
                    if isinstance(item, dict)
                ],
                "question": "请在 allowedNextNodes 中选择 nextNode（action=next 或 skip），必要时选择 sourcePreference；reason 简述依据。",
            }
            parsed, usage = self._invoke_structured(_NEXT_SYSTEM_PROMPT, payload)
            decision["tokenUsage"] = usage or {}
            decision["elapsedMs"] = round((time.perf_counter() - started) * 1000.0, 1)
            chosen = str(parsed.nextNode or "").strip()
            if chosen not in allowed_next:
                decision["fallbackReason"] = f"INVALID_NEXT_NODE:{chosen or '<empty>'}"
                return decision
            preference = str(parsed.sourcePreference or "AUTO").upper()
            if preference not in SOURCE_PREFERENCES:
                preference = "AUTO"
            decision.update(
                {
                    "nextNode": chosen,
                    "sourcePreference": preference,
                    "source": "LLM",
                    "reason": (parsed.reason or "").strip()[:400] or "LLM 选择合法后继",
                    "model": str(getattr(self.settings, "deepseek_model", "") or "") or None,
                    "fallbackReason": None,
                }
            )
            if chosen != deterministic_next:
                # 合法候选都受 DAG 前驱约束：改选其他节点只可能是“提前/延后/重排”，不是丢弃节点
                decision["action"] = "reorder"
            elif parsed.action == "skip":
                decision["action"] = "skip"
            return decision
        except Exception as exc:  # noqa: BLE001 - 编排失败回退确定性路径，不阻断任务
            logger.warning("task orchestration next-node decision failed; fallback deterministic: %s: %s", type(exc).__name__, exc)
            decision["elapsedMs"] = round((time.perf_counter() - started) * 1000.0, 1)
            decision["fallbackReason"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            return decision

    # ------------------------------------------------------------------ decision: failure retry
    def decide_after_failure(
        self,
        *,
        node: str,
        error_code: str,
        error_message: str,
        attempt: int,
        max_retries: int,
        current_source_preference: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        """节点失败后决定 retry（切换数据源）或 fail；默认 fail，不增加原行为上的重试。"""
        decision: dict[str, Any] = {
            "action": "fail",
            "sourcePreference": None,
            "source": "DETERMINISTIC",
            "reason": "不满足重试前提（节点/错误码/次数限制）",
            "promptVersion": TASK_ORCHESTRATION_PROMPT_VERSION,
            "model": None,
            "tokenUsage": {},
            "fallbackReason": None,
            "elapsedMs": 0.0,
        }
        if node not in RETRYABLE_NODES or error_code not in RETRYABLE_ERROR_CODES:
            return decision
        if attempt > max(0, int(max_retries)):
            decision["reason"] = f"已达到重试上限（{max_retries} 次）"
            return decision
        if not self.available:
            decision["fallbackReason"] = "LLM_DISABLED"
            return decision
        started = time.perf_counter()
        try:
            payload = {
                "phase": "NODE_FAILURE",
                "currentNode": node,
                "errorCode": error_code,
                "errorMessage": (error_message or "")[:300],
                "attempt": attempt + 1,
                "maxRetries": max_retries,
                "currentSourcePreference": current_source_preference or "AUTO",
                "allowedActions": ["retry", "fail"],
                "allowedSourcePreferences": ["AMAP", "OSM", "AUTO"],
                "question": "选择 retry（需切换到不同的 sourcePreference，例如 OSM）或 fail，并说明原因。",
            }
            parsed, usage = self._invoke_structured(_FAILURE_SYSTEM_PROMPT, payload)
            decision["tokenUsage"] = usage or {}
            decision["elapsedMs"] = round((time.perf_counter() - started) * 1000.0, 1)
            if parsed.action not in {"retry", "fail"}:
                decision["fallbackReason"] = f"INVALID_ACTION:{parsed.action}"
                return decision
            if parsed.action == "fail":
                decision.update(
                    {
                        "action": "fail",
                        "source": "LLM",
                        "reason": (parsed.reason or "").strip()[:400] or "LLM 决定不重试",
                        "model": str(getattr(self.settings, "deepseek_model", "") or "") or None,
                    }
                )
                return decision
            preference = str(parsed.sourcePreference or "OSM").upper()
            if preference not in {"AMAP", "OSM"}:
                preference = "OSM"
            if preference == (current_source_preference or "AUTO").upper():
                decision["action"] = "fail"
                decision["source"] = "LLM"
                decision["reason"] = "LLM 选择重试但未切换数据源，按失败处理"
                decision["tokenUsage"] = usage or {}
                return decision
            decision.update(
                {
                    "action": "retry",
                    "sourcePreference": preference,
                    "source": "LLM",
                    "reason": (parsed.reason or "").strip()[:400] or f"切换到 {preference} 重试",
                    "model": str(getattr(self.settings, "deepseek_model", "") or "") or None,
                }
            )
            return decision
        except Exception as exc:  # noqa: BLE001
            logger.warning("task orchestration failure decision failed; fallback fail: %s: %s", type(exc).__name__, exc)
            decision["elapsedMs"] = round((time.perf_counter() - started) * 1000.0, 1)
            decision["fallbackReason"] = f"{type(exc).__name__}: {str(exc)[:160]}"
            return decision


def append_decision(plan: dict[str, Any], entry: dict[str, Any]) -> None:
    """把一次编排决策写入 task_plan.orchestration.decisions（最多保留 40 条）。"""
    orchestration = plan.setdefault("orchestration", {})
    if not isinstance(orchestration.get("decisions"), list):
        orchestration["decisions"] = []
    decisions = orchestration["decisions"]
    decisions.append(entry)
    if len(decisions) > 40:
        del decisions[: len(decisions) - 40]
    orchestration["promptVersion"] = TASK_ORCHESTRATION_PROMPT_VERSION
    orchestration["mode"] = "LLM_ORCHESTRATED" if any(item.get("source") == "LLM" for item in decisions) else "DETERMINISTIC"


def build_decision_revision(
    plan: dict[str, Any],
    *,
    node: str,
    decision: dict[str, Any],
    deterministic_next: str | None,
    allowed_next: list[str],
) -> dict[str, Any] | None:
    """若决策偏离确定性路径或选择了非 AUTO 数据源偏好，写入 plan.revisions 并返回；否则 None。"""
    next_node = decision.get("nextNode")
    deviation = next_node is not None and next_node != deterministic_next
    source_pref = str(decision.get("sourcePreference") or "AUTO").upper()
    if not deviation and source_pref == "AUTO":
        return None
    kind = "SOURCE_PREFERENCE"
    deferred: list[str] = []
    if deviation:
        kind = "STEP_REORDER"
        deferred = [deterministic_next] if deterministic_next in PIPELINE_ORDER else []
    return record_revision(
        plan,
        node=node,
        kind=kind,
        reason=str(decision.get("reason") or "").strip() or "任务编排器调整执行顺序",
        decidedBy=str(decision.get("source") or "DETERMINISTIC"),
        fromNode=deterministic_next,
        toNode=next_node,
        deferredNodes=deferred or None,
        note="节点重排：被延后的节点仍会在后续合法时机执行，不会被丢弃",
        sourcePreference=source_pref if source_pref != "AUTO" else None,
        allowedNext=allowed_next,
        orchestrationVersion=TASK_ORCHESTRATION_PROMPT_VERSION,
    )


def now_iso() -> str:
    return utc_now_iso()


__all__ = [
    "PIPELINE_ORDER",
    "PREREQUISITES",
    "RETRYABLE_ERROR_CODES",
    "RETRYABLE_NODES",
    "SOURCE_PREFERENCES",
    "TASK_ORCHESTRATION_PROMPT_VERSION",
    "TaskOrchestrationDecision",
    "TaskOrchestrator",
    "allowed_next_nodes",
    "append_decision",
    "build_decision_revision",
    "can_skip_node",
    "deterministic_next_node",
    "now_iso",
]
