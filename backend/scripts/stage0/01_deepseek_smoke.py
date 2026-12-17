"""阶段 0-A-4(1)：DeepSeek 最小对话。"""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def main() -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    assert api_key, "DEEPSEEK_API_KEY 未设置"
    llm = ChatOpenAI(
        api_key=api_key,
        base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        temperature=0,
    )
    resp = llm.invoke([HumanMessage(content="用一句话说明什么是GIS。")])
    print("=== DeepSeek 最小对话 ===")
    print(resp.content)
    assert resp.content and len(resp.content) > 0, "回答为空"
    print("[PASS] DeepSeek 最小对话")


if __name__ == "__main__":
    main()