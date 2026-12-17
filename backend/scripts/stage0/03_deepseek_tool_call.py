"""阶段 0-A-4(3)：DeepSeek 工具调用。"""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


@tool
def add(a: int, b: int) -> int:
    """两数相加。"""
    return a + b


def main() -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    assert api_key, "DEEPSEEK_API_KEY 未设置"
    llm = ChatOpenAI(
        api_key=api_key,
        base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        temperature=0,
    )
    llm_with_tools = llm.bind_tools([add])
    resp = llm_with_tools.invoke("请调用工具计算 2+3，不要心算。")
    print("=== DeepSeek 工具调用 ===")
    print(resp)
    tool_calls = getattr(resp, "tool_calls", None) or []
    assert tool_calls, "未返回 tool_calls"
    assert tool_calls[0]["name"] == "add", "工具名不是 add"
    print("[PASS] DeepSeek 工具调用")


if __name__ == "__main__":
    main()