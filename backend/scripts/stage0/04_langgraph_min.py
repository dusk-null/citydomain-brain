"""阶段 0-A-4(4)：LangGraph 最小工作流。"""
from typing import TypedDict

from langgraph.graph import END, StateGraph


class S(TypedDict):
    text: str


def n1(s: S) -> S:
    return {"text": s["text"] + " -> n1"}


def n2(s: S) -> S:
    return {"text": s["text"] + " -> n2"}


def main() -> None:
    g = StateGraph(S)
    g.add_node("n1", n1)
    g.add_node("n2", n2)
    g.set_entry_point("n1")
    g.add_edge("n1", "n2")
    g.add_edge("n2", END)
    app = g.compile()
    out = app.invoke({"text": "start"})
    print("=== LangGraph 最小工作流 ===")
    print(out)
    assert out["text"] == "start -> n1 -> n2", f"结果不符：{out}"
    print("[PASS] LangGraph 最小工作流")


if __name__ == "__main__":
    main()