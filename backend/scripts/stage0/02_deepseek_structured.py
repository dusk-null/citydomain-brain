"""阶段 0-A-4(2)：DeepSeek 结构化输出。"""
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


class SummaryOut(BaseModel):
    summary: str = Field(description="一句话总结")
    keywords: list[str] = Field(description="3 个关键词")


def main() -> None:
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    assert api_key, "DEEPSEEK_API_KEY 未设置"
    llm = ChatOpenAI(
        api_key=api_key,
        base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
        temperature=0,
    )
    structured = llm.with_structured_output(SummaryOut)
    out = structured.invoke("用一句话总结GIS，并给3个关键词。")
    print("=== DeepSeek 结构化输出 ===")
    print(out)
    assert isinstance(out, SummaryOut), "返回不是 SummaryOut"
    assert out.summary, "summary 为空"
    assert len(out.keywords) >= 3, "keywords 少于 3 个"
    print("[PASS] DeepSeek 结构化输出")


if __name__ == "__main__":
    main()