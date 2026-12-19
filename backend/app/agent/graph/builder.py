"""LangGraph 工作流构建与执行适配器（Agent 层实现 Application 的 AnalysisWorkflowPort）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.graph.checkpoint import save_checkpoint_after_node, wrap_checkpoint_node
from app.agent.graph.nodes import WorkflowNodes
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


def route_after_clarification(state: AnalysisState) -> str:
    return "clarify" if state.get("awaiting_clarification") else "continue"


@dataclass
class AnalysisWorkflow:
    graph: Any
    nodes: WorkflowNodes
    node_names: tuple[str, ...]
    task_store: TaskStorePort
    workspace_getter: Callable[[str], Any]
    checkpoint_hook_getter: Callable[[], Any] | None = field(default=None)

    def invoke(self, initial_state: dict[str, Any]) -> dict[str, Any]:
        return self.graph.invoke(initial_state, {"recursion_limit": 80})

    def node_callable(self, name: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
        return getattr(self.nodes, name)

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
    for checkpoint_node, fn in (
        ("acquire_region_data", nodes.acquire_region_data),
        ("normalize_spatial_data", nodes.normalize_spatial_data),
        ("run_coverage_analysis", nodes.run_coverage_analysis),
        ("generate_candidates", nodes.generate_candidates),
        ("run_optimization", nodes.run_optimization),
        ("build_evidence", nodes.build_evidence),
        ("generate_explanation", nodes.generate_explanation),
        ("post_validate", nodes.post_validate),
        ("persist_result", nodes.persist_result),
    ):
        graph.add_node(
            checkpoint_node,
            wrap_checkpoint_node(
                checkpoint_node,
                fn,
                task_store=task_store,
                workspace_getter=workspace_getter,
                checkpoint_hook_getter=checkpoint_hook_getter,
            ),
        )
    graph.add_node("detect_environment", nodes.detect_environment)
    graph.add_node("select_algorithm", nodes.select_algorithm)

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
    graph.add_edge("plan_capabilities", "acquire_region_data")
    graph.add_edge("acquire_region_data", "normalize_spatial_data")
    graph.add_edge("normalize_spatial_data", "detect_environment")
    graph.add_edge("detect_environment", "select_algorithm")
    graph.add_edge("select_algorithm", "run_coverage_analysis")
    graph.add_edge("run_coverage_analysis", "generate_candidates")
    graph.add_edge("generate_candidates", "run_optimization")
    graph.add_edge("run_optimization", "build_evidence")
    graph.add_edge("build_evidence", "generate_explanation")
    graph.add_edge("generate_explanation", "post_validate")
    graph.add_edge("post_validate", "persist_result")
    graph.add_edge("persist_result", END)
    return AnalysisWorkflow(
        graph=graph.compile(),
        nodes=nodes,
        node_names=NODE_NAMES,
        task_store=task_store,
        workspace_getter=workspace_getter,
        checkpoint_hook_getter=checkpoint_hook_getter,
    )


__all__ = ["NODE_NAMES", "AnalysisWorkflow", "build_workflow", "route_after_clarification"]
