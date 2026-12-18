"""LangGraph 工作流构建：16 个节点 + 澄清条件边。"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.graph.checkpoint import wrap_checkpoint_node
from app.agent.graph.nodes import WorkflowNodes
from app.agent.graph.state import AnalysisState


def route_after_clarification(state: AnalysisState) -> str:
    return "clarify" if state.get("awaiting_clarification") else "continue"


def build_workflow(container: Any):
    nodes = WorkflowNodes(container)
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
        graph.add_node(checkpoint_node, wrap_checkpoint_node(container, checkpoint_node, fn))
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
    return graph.compile(), nodes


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
