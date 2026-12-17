"""Agent 固定测试集在线评估（DeepSeek 结构化解析回归，可选、会产生少量模型调用）。

运行（backend 目录，.env 已配置 DEEPSEEK_API_KEY）：
    python scripts/eval_agent_live.py
结果写入 ../docs/samples/agent-live-eval.json。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agent.llm import RequestParser  # noqa: E402
from app.core.config import Settings  # noqa: E402

FIXTURE = BACKEND_DIR / "tests" / "fixtures" / "agent_requests.jsonl"


def main() -> None:
    settings = Settings()
    parser = RequestParser(settings)
    if not parser.llm_available:
        print("DEEPSEEK_API_KEY / AGENT_LLM_ENABLED 未配置，无法在线评估")
        sys.exit(2)
    cases = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = []
    counts = {"total": len(cases), "typeOk": 0, "countOk": 0, "thresholdOk": 0, "allOk": 0, "errors": 0}
    started = time.perf_counter()
    for case in cases:
        exp = case["expected"]
        try:
            outcome = parser.parse(case["prompt"], "PHARMACY")
            got = outcome.parsed
            type_ok = got.applicationType == exp["applicationType"]
            count_ok = got.newFacilityCount == exp["newFacilityCount"]
            if exp["serviceThresholdMeters"] is None:
                threshold_ok = got.serviceThresholdMeters is None
            else:
                threshold_ok = got.serviceThresholdMeters is not None and abs(float(got.serviceThresholdMeters) - float(exp["serviceThresholdMeters"])) < 1e-6
            all_ok = type_ok and count_ok and threshold_ok
            counts["typeOk"] += int(type_ok)
            counts["countOk"] += int(count_ok)
            counts["thresholdOk"] += int(threshold_ok)
            counts["allOk"] += int(all_ok)
            rows.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "source": outcome.source,
                    "expected": exp,
                    "got": {
                        "applicationType": got.applicationType,
                        "newFacilityCount": got.newFacilityCount,
                        "serviceThresholdMeters": got.serviceThresholdMeters,
                    },
                    "typeOk": type_ok,
                    "countOk": count_ok,
                    "thresholdOk": threshold_ok,
                    "allOk": all_ok,
                    "warning": outcome.warning,
                }
            )
            mark = "OK " if all_ok else "DIFF"
            print(f"[{mark}] {case['id']} {case['category']} -> type={got.applicationType} count={got.newFacilityCount} threshold={got.serviceThresholdMeters} source={outcome.source}")
        except Exception as exc:  # noqa: BLE001
            counts["errors"] += 1
            rows.append({"id": case["id"], "category": case["category"], "error": f"{type(exc).__name__}: {exc}"})
            print(f"[ERR ] {case['id']} {type(exc).__name__}: {exc}")
    elapsed = time.perf_counter() - started
    payload = {
        "evaluatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model": settings.deepseek_model,
        "elapsedSeconds": round(elapsed, 2),
        "counts": counts,
        "accuracy": {
            "applicationType": round(counts["typeOk"] / len(cases), 4),
            "newFacilityCount": round(counts["countOk"] / len(cases), 4),
            "serviceThresholdMeters": round(counts["thresholdOk"] / len(cases), 4),
            "allFields": round(counts["allOk"] / len(cases), 4),
        },
        "note": "在线评估仅用于模型解析回归；离线自动化测试使用确定性规则解析，不依赖网络。LLM 解析值一律经后端 ParameterSpec 二次校验。",
        "rows": rows,
    }
    out_dir = BACKEND_DIR.parent / "docs" / "samples"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "agent-live-eval.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("SUMMARY", json.dumps({"counts": counts, "accuracy": payload["accuracy"], "elapsedSeconds": payload["elapsedSeconds"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
