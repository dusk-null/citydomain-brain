"""受限代码沙箱：供 Agent 工具 ``run_code_sandbox`` 执行模型临时生成的 Python 计算。

隔离策略（best-effort，不是对抗恶意代码的强安全边界）：

- 静态 AST 校验：只允许纯计算标准库白名单导入；禁止 ``open/eval/exec/compile/__import__``、
  双下划线属性、以及常见文件/进程/网络模块；
- 独立子进程：``python -I -B -``（isolated + no bytecode），不继承宿主 ``sys.path``/用户 site；
- 干净环境：只保留系统必需变量，**不传递任何 API Key / 数据库地址等密钥**；
- 临时工作目录：数据以 ``data.json`` 注入，运行结束立即删除目录；
- 超时强杀 + 输出截断；POSIX 下额外设置 CPU/内存/写入大小/文件描述符 rlimit；
- 结果只以 stdout/stderr/JSON 返回，不接触宿主对象。

如果需要对不可信输入做真正安全隔离，应改用容器/微虚拟机（本模块不声称提供该保证）。
"""

from __future__ import annotations

import ast
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_CODE_CHARS = 8000
MAX_DATA_BYTES = 200_000
MAX_OUTPUT_CHARS = 4000
DEFAULT_TIMEOUT_SECONDS = 5.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 10.0
RESULT_MARKER = "__SANDBOX_RESULT_JSON__="

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "math",
        "statistics",
        "json",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "re",
        "decimal",
        "fractions",
        "random",
        "csv",
        "io",
        "hashlib",
        "base64",
        "bisect",
        "heapq",
        "operator",
        "string",
        "textwrap",
        "typing",
        "dataclasses",
        "enum",
        "time",
        "unicodedata",
        "numbers",
    }
)

# 禁止出现的名字（含内置危险函数与常见逃逸入口）
FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "input",
        "breakpoint",
        "exit",
        "quit",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "help",
        "memoryview",
        "__builtins__",
        "__loader__",
        "__spec__",
        "__file__",
    }
)

FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {
        "system",
        "popen",
        "spawn",
        "fork",
        "execv",
        "execve",
        "execvp",
        "remove",
        "unlink",
        "rmdir",
        "rmtree",
        "rename",
        "chmod",
        "chown",
        "open",
        "write_text",
        "write_bytes",
        "read_text",
        "read_bytes",
        "connect",
        "urlopen",
        "request",
        "subclasses",
        "subclasshook",
        "mro",
        "bases",
    }
)

_PRELUDE = """import json as __json
with open("data.json", "r", encoding="utf-8") as __f:
    DATA = __json.load(__f)
"""

_FOOTER = """
try:
    __cdb_result = result
except NameError:
    __cdb_result = None
if __cdb_result is not None:
    print("\\n__SANDBOX_RESULT_JSON__=" + __json.dumps(__cdb_result, ensure_ascii=False, default=str))
"""


def sandbox_policy(timeout_seconds: float) -> dict[str, Any]:
    return {
        "isolation": "BEST_EFFORT_SUBPROCESS",
        "allowedImports": "纯计算标准库白名单（math/statistics/json/csv/datetime/collections/itertools/re/decimal 等）",
        "cleanEnv": True,
        "timeoutSeconds": timeout_seconds,
        "resourceLimits": "posix rlimit + timeout" if os.name != "nt" else "timeout only (windows)",
        "note": "独立子进程 + AST 白名单 + 干净环境 + 临时目录 + 超时；尽力而为隔离，不是对抗恶意代码的强安全边界。",
    }


def validate_code(code: str) -> tuple[bool, dict[str, Any] | None]:
    """静态校验代码；返回 (ok, error_payload)。"""
    if not isinstance(code, str) or not code.strip():
        return False, {"ok": False, "error": "SANDBOX_CODE_REQUIRED", "message": "code 不能为空"}
    if len(code) > MAX_CODE_CHARS:
        return False, {
            "ok": False,
            "error": "SANDBOX_CODE_TOO_LONG",
            "message": f"代码长度 {len(code)} 超过上限 {MAX_CODE_CHARS} 字符",
        }
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, {
            "ok": False,
            "error": "SANDBOX_SYNTAX_ERROR",
            "message": f"Python 语法错误：{exc.msg}（第 {exc.lineno} 行）",
        }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = (alias.name or "").split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    return False, {
                        "ok": False,
                        "error": "SANDBOX_IMPORT_BLOCKED",
                        "message": f"禁止导入模块：{alias.name}（仅允许纯计算标准库：{', '.join(sorted(ALLOWED_IMPORTS))}）",
                    }
        elif isinstance(node, ast.ImportFrom):
            module = (node.module or "").split(".")[0]
            if node.level or module not in ALLOWED_IMPORTS:
                return False, {
                    "ok": False,
                    "error": "SANDBOX_IMPORT_BLOCKED",
                    "message": f"禁止导入模块：{node.module or '.' * node.level}（仅允许纯计算标准库）",
                }
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or node.id.startswith("__"):
                return False, {
                    "ok": False,
                    "error": "SANDBOX_NAME_BLOCKED",
                    "message": f"禁止使用名称：{node.id}",
                }
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTRS or node.attr.startswith("__"):
                return False, {
                    "ok": False,
                    "error": "SANDBOX_ATTRIBUTE_BLOCKED",
                    "message": f"禁止访问属性：{node.attr}",
                }
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in FORBIDDEN_NAMES:
                return False, {
                    "ok": False,
                    "error": "SANDBOX_CALL_BLOCKED",
                    "message": f"禁止调用：{func.id}",
                }
    return True, None


def _clean_env(tempdir: str) -> dict[str, str]:
    env: dict[str, str] = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TEMP": tempdir,
        "TMP": tempdir,
        "TMPDIR": tempdir,
    }
    for key in ("SYSTEMROOT", "WINDIR"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _posix_limits(timeout_seconds: float):
    """返回 preexec_fn（仅 POSIX）；Windows 返回 None。"""
    if os.name == "nt":
        return None
    try:
        import resource
    except Exception:  # noqa: BLE001 - 平台不支持 resource 时退化为仅超时
        return None

    def _apply() -> None:
        cpu = max(1, int(math.ceil(timeout_seconds)))
        for limit, value in (
            (resource.RLIMIT_CPU, (cpu, cpu + 1)),
            (resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024)),
            (resource.RLIMIT_FSIZE, (2 * 1024 * 1024, 2 * 1024 * 1024)),
            (resource.RLIMIT_NOFILE, (32, 32)),
        ):
            try:
                resource.setrlimit(limit, value)
            except Exception:  # noqa: BLE001
                pass

    return _apply


def _clip(text: str | None) -> tuple[str, bool]:
    value = text if isinstance(text, str) else ("" if text is None else str(text))
    if len(value) <= MAX_OUTPUT_CHARS:
        return value, False
    return value[:MAX_OUTPUT_CHARS], True


def _decode(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _failure_message(stderr: str, exit_code: int | None) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if lines:
        return lines[-1][:300]
    return f"沙箱进程异常退出（exitCode={exit_code}）"


def run_python_sandbox(
    code: str,
    *,
    data: dict[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """在受限子进程中执行 Python 代码；只返回数据结果，不抛出业务异常。"""
    started = time.perf_counter()
    timeout = max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, float(timeout_seconds or DEFAULT_TIMEOUT_SECONDS)))
    policy = sandbox_policy(timeout)
    ok, error_payload = validate_code(code)
    if not ok:
        return {
            **(error_payload or {"ok": False, "error": "SANDBOX_REJECTED"}),
            "stdout": "",
            "stderr": "",
            "stdoutTruncated": False,
            "timedOut": False,
            "durationMs": round((time.perf_counter() - started) * 1000.0, 2),
            "sandbox": policy,
        }
    payload = data if isinstance(data, dict) else {}
    try:
        data_json = json.dumps(payload, ensure_ascii=False, default=str)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": "SANDBOX_DATA_INVALID",
            "message": f"data 无法序列化为 JSON：{type(exc).__name__}: {exc}",
            "stdout": "",
            "stderr": "",
            "stdoutTruncated": False,
            "timedOut": False,
            "durationMs": round((time.perf_counter() - started) * 1000.0, 2),
            "sandbox": policy,
        }
    if len(data_json.encode("utf-8")) > MAX_DATA_BYTES:
        return {
            "ok": False,
            "error": "SANDBOX_DATA_TOO_LARGE",
            "message": f"data 序列化后超过 {MAX_DATA_BYTES} 字节上限",
            "stdout": "",
            "stderr": "",
            "stdoutTruncated": False,
            "timedOut": False,
            "durationMs": round((time.perf_counter() - started) * 1000.0, 2),
            "sandbox": policy,
        }
    tempdir = tempfile.mkdtemp(prefix="cdb_sandbox_")
    try:
        Path(tempdir, "data.json").write_text(data_json, encoding="utf-8")
        script = _PRELUDE + "\n" + code + "\n" + _FOOTER
        kwargs: dict[str, Any] = {
            "input": script,
            "cwd": tempdir,
            "env": _clean_env(tempdir),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
        }
        preexec = _posix_limits(timeout)
        if preexec is not None:
            kwargs["preexec_fn"] = preexec
        try:
            proc = subprocess.run([sys.executable, "-I", "-B", "-"], **kwargs)  # noqa: S603 - 固定解释器与参数，输入为用户代码但已过 AST 白名单
        except subprocess.TimeoutExpired as exc:
            stdout, _ = _clip(_decode(exc.stdout))
            stderr, _ = _clip(_decode(exc.stderr))
            return {
                "ok": False,
                "error": "SANDBOX_TIMEOUT",
                "message": f"沙箱执行超时（>{timeout:g} 秒），子进程已终止",
                "stdout": stdout,
                "stderr": stderr,
                "stdoutTruncated": False,
                "timedOut": True,
                "durationMs": round((time.perf_counter() - started) * 1000.0, 2),
                "sandbox": policy,
            }
    finally:
        shutil.rmtree(tempdir, ignore_errors=True)
    raw_stdout = proc.stdout or ""
    raw_stderr = proc.stderr or ""
    parsed_result: Any = None
    marker_index = raw_stdout.rfind(RESULT_MARKER)
    if marker_index >= 0:
        marker_line = raw_stdout[marker_index:].splitlines()[0]
        try:
            parsed_result = json.loads(marker_line[len(RESULT_MARKER) :])
        except Exception:  # noqa: BLE001 - 结果标记解析失败不影响 stdout 展示
            parsed_result = None
        raw_stdout = raw_stdout[:marker_index].rstrip()
    stdout, stdout_truncated = _clip(raw_stdout)
    stderr, stderr_truncated = _clip(raw_stderr)
    duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": "SANDBOX_RUNTIME_ERROR",
            "message": _failure_message(raw_stderr, proc.returncode),
            "exitCode": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "stdoutTruncated": stdout_truncated,
            "stderrTruncated": stderr_truncated,
            "result": parsed_result,
            "timedOut": False,
            "durationMs": duration_ms,
            "sandbox": policy,
        }
    return {
        "ok": True,
        "exitCode": 0,
        "stdout": stdout,
        "stderr": stderr,
        "stdoutTruncated": stdout_truncated,
        "stderrTruncated": stderr_truncated,
        "result": parsed_result,
        "timedOut": False,
        "durationMs": duration_ms,
        "sandbox": policy,
    }


__all__ = [
    "ALLOWED_IMPORTS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_CODE_CHARS",
    "MAX_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "run_python_sandbox",
    "sandbox_policy",
    "validate_code",
]
