"""阶段 1 对话 Agent 最小 LangGraph：parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters。"""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.agent.conversation.nodes import ConversationNodes
from app.agent.conversation.state import AgentConversationState
from app.agent.skills.registry import SkillRegistry
from app.application.agent_parameter_governance import ParameterGovernanceService
from app.application.agent_request_parsing import RequestParsingService
from app.application.services import ApplicationServices

CONVERSATION_NODE_NAMES: tuple[str, ...] = (
    "parse_intent",
    "extract_parameters",
    "resolve_region_intent",
    "resolve_parameters",
    "validate_parameters",
    "check_clarification",
    "plan_capabilities",
    "execute_tools",
)


def route_after_check_clarification(state: AgentConversationState) -> str:
    """只有用户明确确认且参数/区域校验通过时才进入 Planner→Tools；其余情况仅返回对话回执。"""
    return "execute" if state.get("next_action") == "execute" else "end"


def build_conversation_workflow(
    *,
    application: ApplicationServices,
    skills: SkillRegistry,
    request_parsing_service: RequestParsingService,
    parameter_governance: ParameterGovernanceService,
):
    nodes = ConversationNodes(
        application=application,
        skills=skills,
        request_parsing_service=request_parsing_service,
        parameter_governance=parameter_governance,
    )
    graph = StateGraph(AgentConversationState)
    graph.add_node("parse_intent", nodes.parse_intent)
    graph.add_node("extract_parameters", nodes.extract_parameters)
    graph.add_node("resolve_region_intent", nodes.resolve_region_intent)
    graph.add_node("resolve_parameters", nodes.resolve_parameters)
    graph.add_node("validate_parameters", nodes.validate_parameters)
    graph.add_node("check_clarification", nodes.check_clarification)
    graph.add_node("plan_capabilities", nodes.plan_capabilities)
    graph.add_node("execute_tools", nodes.execute_tools)
    graph.add_edge(START, "parse_intent")
    graph.add_edge("parse_intent", "extract_parameters")
    graph.add_edge("extract_parameters", "resolve_region_intent")
    graph.add_edge("resolve_region_intent", "resolve_parameters")
    graph.add_edge("resolve_parameters", "validate_parameters")
    graph.add_edge("validate_parameters", "check_clarification")
    graph.add_conditional_edges(
        "check_clarification",
        route_after_check_clarification,
        {"execute": "plan_capabilities", "end": END},
    )
    graph.add_edge("plan_capabilities", "execute_tools")
    graph.add_edge("execute_tools", END)
    return graph.compile(), nodes


__all__ = ["CONVERSATION_NODE_NAMES", "build_conversation_workflow", "route_after_check_clarification"]
