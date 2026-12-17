"""阶段 1 对话 Agent 最小 LangGraph：parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters。"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.conversation.nodes import ConversationNodes
from app.agent.conversation.state import AgentConversationState

CONVERSATION_NODE_NAMES: tuple[str, ...] = (
    "parse_intent",
    "extract_parameters",
    "resolve_region_intent",
    "resolve_parameters",
    "validate_parameters",
)


def build_conversation_workflow(container: Any):
    nodes = ConversationNodes(container)
    graph = StateGraph(AgentConversationState)
    graph.add_node("parse_intent", nodes.parse_intent)
    graph.add_node("extract_parameters", nodes.extract_parameters)
    graph.add_node("resolve_region_intent", nodes.resolve_region_intent)
    graph.add_node("resolve_parameters", nodes.resolve_parameters)
    graph.add_node("validate_parameters", nodes.validate_parameters)
    graph.add_edge(START, "parse_intent")
    graph.add_edge("parse_intent", "extract_parameters")
    graph.add_edge("extract_parameters", "resolve_region_intent")
    graph.add_edge("resolve_region_intent", "resolve_parameters")
    graph.add_edge("resolve_parameters", "validate_parameters")
    graph.add_edge("validate_parameters", END)
    return graph.compile(), nodes


__all__ = ["CONVERSATION_NODE_NAMES", "build_conversation_workflow"]
