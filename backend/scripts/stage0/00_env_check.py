"""阶段 0：检查 .env 是否被正确加载。"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def main() -> None:
    print("=== .env 检查 ===")
    checks = {
        "DEEPSEEK_API_KEY": bool(os.environ.get("DEEPSEEK_API_KEY")),
        "DEEPSEEK_BASE_URL": os.environ.get("DEEPSEEK_BASE_URL"),
        "DEEPSEEK_MODEL": os.environ.get("DEEPSEEK_MODEL"),
        "AMAP_WEB_SERVICE_KEY": bool(os.environ.get("AMAP_WEB_SERVICE_KEY")),
    }
    for k, v in checks.items():
        print(f"{k}: {v}")
    assert checks["DEEPSEEK_API_KEY"], "DEEPSEEK_API_KEY 未设置"
    assert checks["DEEPSEEK_BASE_URL"], "DEEPSEEK_BASE_URL 未设置"
    assert checks["DEEPSEEK_MODEL"], "DEEPSEEK_MODEL 未设置"
    assert checks["AMAP_WEB_SERVICE_KEY"], "AMAP_WEB_SERVICE_KEY 未设置"
    print("[PASS] .env 加载正常")


if __name__ == "__main__":
    main()