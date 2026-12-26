"""LangGraph 工作流构建与执行适配器（Agent 层实现 Application 的 AnalysisWorkflowPort）。

任务执行管线（固定前置解析/规划节点 + 11 个 GIS 节点 + 节点级编排中枢）：

- 前置节点 ``parse_intent → ... → orchestrate_plan`` 为确定性参数治理；
- 之后 ``orchestrate_next`` 作为编排中枢：每个 GIS 节点执行完后由它在 DAG 合法后继中决定下一步
  （LLM 可用时询问任务编排器，不可用/非法时确定性回退），实现节点重排/安全跳过/失败重试；
- ``persist_result`` 后直接结束。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.graph.checkpoint import save_checkpoint_after_node, wrap_checkpoint_node
from app.agent.graph.nodes import WorkflowNodes
from app.agent.graph.orchestrator import PIPELINE_ORDER, next_node_after
from app.agent.graph.state import AnalysisState
from app.application.agent_parameter_governance import ParameterGovernanceService
from app.application.agent_request_parsing import RequestParsingService
from app.application.ports import EventPublisherPort, TaskStorePort
from app.application.services import ApplicationServices

NODE_NAMES: tuple[str, ...] = (
    "parse_intent",
    "extract_parameters",
    "resolve_parameters",
    "validate_parameters",
    "check_clarification",
    "plan_capabilities",
    "orchestrate_plan",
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

CHECKPOINT_NODES: frozenset[str] = frozenset(
    {
        "acquire_region_data",
        "normalize_spatial_data",
        "run_coverage_analysis",
        "generate_candidates",
        "run_optimization",
        "build_evidence",
        "generate_explanation",
        "post_validate",
        "persist_result",
    }
)


def route_after_clarification(state: AnalysisState) -> str:
    return "clarify" if state.get("awaiting_clarification") else "continue"


def route_after_generate_candidates(state: AnalysisState) -> str:
    """兼容导出：旧的 generate_candidates 条件路由（k=0 跳过 run_optimization）。"""
    next_node = next_node_after("generate_candidates", state)
    return "run_optimization" if next_node == "run_optimization" else "build_evidence"


def route_after_orchestration(state: AnalysisState) -> str:
    target = str(state.get("orchestration_next") or "END")
    return target if target in PIPELINE_ORDER else "END"


@dataclass
class AnalysisWorkflow:
    graph: Any
    nodes: WorkflowNodes
    node_names: tuple[str, ...]
    task_store: TaskStorePort
    workspace_getter: Callable[[str], Any]
    checkpoint_hook_getter: Callable[[], Any] | None = field(default=None)

    def invoke(self, initial_state: dict[str, Any]) -> dict[str, Any]:
        return self.graph.invoke(initial_state, {"recursion_limit": 100})

    def node_callable(self, name: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
        return getattr(self.nodes, name)

    def next_node(self, name: str, state: dict[str, Any]) -> str | None:
        """确定性后继（兼容旧调用方/测试）；实际图与恢复使用 ``advance`` 的编排决策。"""
        if name == "persist_result":
            return None
        if name == "orchestrate_plan":
            return "acquire_region_data"
        return next_node_after(name, state)

    def advance(self, node_name: str, state: dict[str, Any]) -> dict[str, Any]:
        """执行节点级编排中枢（与图中 orchestrate_next 节点同一逻辑），返回下一步与状态更新。"""
        if node_name == "persist_result":
            return {"orchestration_next": None}
        if node_name == "orchestrate_plan" or node_name in PIPELINE_ORDER:
            hub_state = dict(state)
            hub_state["last_executed_node"] = node_name
            update = self.nodes.orchestrate_next(hub_state)
            if isinstance(update, dict):
                return update
        return {"orchestration_next": self.next_node(node_name, state)}

    def save_checkpoint(self, task_id: str, node_name: str, state_before: dict[str, Any], update: dict[str, Any] | None) -> None:
        save_checkpoint_after_node(self.task_store, self.workspace_getter, self.checkpoint_hook_getter, task_id, node_name, state_before, update)


def build_workflow(
    *,
    task_store: TaskStorePort,
    publisher: EventPublisherPort,
    application: ApplicationServices,
    request_parsing_service: RequestParsingService,
    parameter_governance: ParameterGovernanceService,
    explainer: Any,
    capabilities: Any,
    skills: Any,
    workspace_getter: Callable[[str], Any],
    checkpoint_hook_getter: Callable[[], Any] | None = None,
) -> AnalysisWorkflow:
    nodes = WorkflowNodes(
        task_store=task_store,
        publisher=publisher,
        application=application,
        request_parsing_service=request_parsing_service,
        parameter_governance=parameter_governance,
        explainer=explainer,
        capabilities=capabilities,
        skills=skills,
        workspace_getter=workspace_getter,
    )
    graph = StateGraph(AnalysisState)
    graph.add_node("parse_intent", nodes.parse_intent)
    graph.add_node("extract_parameters", nodes.extract_parameters)
    graph.add_node("resolve_parameters", nodes.resolve_parameters)
    graph.add_node("validate_parameters", nodes.validate_parameters)
    graph.add_node("check_clarification", nodes.check_clarification)
    graph.add_node("plan_capabilities", nodes.plan_capabilities)
    graph.add_node("orchestrate_plan", nodes.orchestrate_plan)

    # GIS 节点统一套上「失败重试编排」外壳；重节点额外叠加 checkpoint
    for node in PIPELINE_ORDER:
        fn: Callable[[dict[str, Any]], dict[str, Any]] = nodes.wrap_retryable_node(node, getattr(nodes, node))
        if node in CHECKPOINT_NODES:
            fn = wrap_checkpoint_node(
                node,
                fn,
                task_store=task_store,
                workspace_getter=workspace_getter,
                checkpoint_hook_getter=checkpoint_hook_getter,
            )
        graph.add_node(node, fn)
    graph.add_node("orchestrate_next", nodes.orchestrate_next)

    graph.add_edge(START, "parse_intent")
    graph.add_edge("parse_intent", "extract_parameters")
    graph.add_edge("extract_parameters", "resolve_parameters")
    graph.add_edge("resolve_parameters", "validate_parameters")
    graph.add_edge("validate_parameters", "check_clarification")
    graph.add_conditional_edges(
        "check_clarification",
        route_after_clarification,
        {"clarify": END, "continue": "plan_capabilities"},
    )
    graph.add_edge("plan_capabilities", "orchestrate_plan")
    graph.add_edge("orchestrate_plan", "orchestrate_next")
    for node in PIPELINE_ORDER:
        if node == "persist_result":
            graph.add_edge("persist_result", END)
        else:
            graph.add_edge(node, "orchestrate_next")
    orchestration_targets: dict[str, Any] = {node: node for node in PIPELINE_ORDER}
    orchestration_targets["END"] = END
    graph.add_conditional_edges("orchestrate_next", route_after_orchestration, orchestration_targets)
    return AnalysisWorkflow(
        graph=graph.compile(),
        nodes=nodes,
        node_names=NODE_NAMES,
        task_store=task_store,
        workspace_getter=workspace_getter,
        checkpoint_hook_getter=checkpoint_hook_getter,
    )


__all__ = [
    "CHECKPOINT_NODES",
    "NODE_NAMES",
    "AnalysisWorkflow",
    "build_workflow",
    "route_after_clarification",
    "route_after_generate_candidates",
    "route_after_orchestration",
]
