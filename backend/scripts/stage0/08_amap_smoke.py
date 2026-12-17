"""阶段 0-B-2：高德地理编码、行政区边界、POI 查询。"""
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

KEY = os.environ.get("AMAP_WEB_SERVICE_KEY", "")
BASE = "https://restapi.amap.com/v3"


def check(resp: httpx.Response, label: str) -> dict:
    resp.raise_for_status()
    data = resp.json()
    ok = data.get("status") == "1"
    print(f"[{label}] status={data.get('status')} info={data.get('info')} count={data.get('count', '-')}")
    if not ok:
        print(f"[{label}] 失败样本: {data}")
    return data


def main() -> None:
    assert KEY, "AMAP_WEB_SERVICE_KEY 未设置"
    with httpx.Client(timeout=15) as client:
        r = client.get(f"{BASE}/geocode/geo", params={"key": KEY, "address": "深圳大学", "city": "深圳市"})
        d = check(r, "geocode")
        assert d.get("status") == "1" and d.get("geocodes"), "地理编码失败"

        r = client.get(f"{BASE}/config/district", params={"key": KEY, "keywords": "南山区", "subdistrict": 0, "extensions": "all"})
        d = check(r, "district")
        assert d.get("status") == "1" and d.get("districts"), "行政区边界失败"

        r = client.get(f"{BASE}/place/text", params={"key": KEY, "keywords": "药店", "city": "深圳市", "offset": 5, "page": 1})
        d = check(r, "poi")
        assert d.get("status") == "1", "POI 查询失败"

        r = client.get(f"{BASE}/geocode/geo", params={"key": "invalid_key", "address": "深圳大学"})
        d = check(r, "geocode-invalid")
        assert d.get("status") != "1", "无效 Key 应返回失败"

    print("[PASS] 高德三类接口 + 失败样本")


if __name__ == "__main__":
    main()