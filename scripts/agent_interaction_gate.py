#!/usr/bin/env python3
"""Agent interaction quality regression gate.

Local:
    python scripts/agent_interaction_gate.py --with-e2e
Full (CI/nightly):
    python scripts/agent_interaction_gate.py --with-e2e --full-backend

No real LLM/AMap/network is required. The deterministic full-stack E2E runner starts its
own isolated backend/Vite processes and never stops an existing user dev server.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"


def _python() -> str:
    venv = BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return str(venv) if venv.exists() else sys.executable


def _npm() -> str:
    return shutil.which("npm.cmd") or shutil.which("npm") or "npm"


def _run(label: str, args: list[str], cwd: Path) -> None:
    print(f"\n== {label} ==", flush=True)
    print(" ", " ".join(args), flush=True)
    subprocess.run(args, cwd=str(cwd), check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-e2e", action="store_true", help="also run deterministic Playwright full-stack E2E")
    parser.add_argument("--full-backend", action="store_true", help="also run the complete backend pytest suite")
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--backend-only", action="store_true")
    args = parser.parse_args()
    py = _python()
    _run("Backend Ruff", [py, "-m", "ruff", "check", "app", "tests"], BACKEND)
    focused = [
        "tests/interaction",
        "tests/api/test_agent_chat.py",
        "tests/api/test_agent_chat_stream.py",
        "tests/api/test_agent_chat_failures.py",
        "tests/api/test_agent_chat_small_talk.py",
        "tests/api/test_agent_chat_planner.py",
        "tests/api/test_agent_parse.py",
        "tests/api/test_agent_confirmations.py",
        "tests/api/test_confirmation_security_phase8.py",
        "tests/api/test_selected_location_context.py",
        "tests/api/test_agent_user_location.py",
        "tests/api/test_map_location.py",
        "tests/api/test_map_location_pending.py",
        "tests/api/test_persistence.py",
        "tests/api/test_stability_phase9.py",
        "tests/agent",
    ]
    _run("Backend Agent interaction regression tests", [py, "-m", "pytest", *focused, "-q", "--disable-warnings", "--maxfail=1", "-p", "no:cacheprovider"], BACKEND)
    if args.full_backend:
        _run("Backend full pytest suite", [py, "-m", "pytest", "tests", "-q", "--disable-warnings", "--maxfail=1", "-p", "no:cacheprovider"], BACKEND)
    if args.skip_frontend or args.backend_only:
        print("\nRegression gate (backend) passed.")
        return 0
    npm = _npm()
    for label, script in (("Frontend typecheck", "typecheck"), ("Frontend lint", "lint"), ("Frontend unit tests", "test"), ("Frontend build", "build")):
        _run(label, [npm, "run", script], FRONTEND)
    if args.with_e2e:
        node = shutil.which("node") or "node"
        _run("Deterministic full-stack interaction E2E", [node, "scripts/run-interaction-e2e.mjs"], FRONTEND)
    print("\nAgent interaction quality regression gate passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
