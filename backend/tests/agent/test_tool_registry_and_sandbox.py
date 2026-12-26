"""工具注册表化（可插拔工具）与代码沙箱测试。"""

from __future__ import annotations

import textwrap
from types import SimpleNamespace

from app.agent.sandbox import ALLOWED_IMPORTS, run_python_sandbox, validate_code
from app.agent.security import classify_tool_effect, is_write_authorized
from app.agent.tool_loop import AgentToolLoop
from app.agent.tool_schemas import SYSTEM_PROMPT, RunCodeSandboxArgs
from app.agent.tools.builtin import build_builtin_specs, build_default_tool_registry
from app.agent.tools.registry import ToolRegistry, ToolRuntime
from tests.conftest import make_settings

BUILTIN_NAMES = {
    "analysis_run_workflow",
    "region_resolve_administrative",
    "region_resolve_address_buffer",
    "list_recent_tasks",
    "get_task_status",
    "get_task_result_summary",
    "compare_analysis_tasks",
    "compare_what_if_scenarios",
    "diagnose_analysis_gap",
    "cancel_task",
    "retry_task",
    "export_analysis_report",
    "get_task_audit_summary",
    "remember_user_preference",
    "recall_user_preferences",
    "run_code_sandbox",
}


def _loop(settings=None) -> AgentToolLoop:
    return AgentToolLoop(
        settings or make_settings(),
        query_service=SimpleNamespace(),
        task_service=SimpleNamespace(),
        skills=SimpleNamespace(),
        application=SimpleNamespace(),
    )


# ------------------------------------------------------------------ registry


def test_default_registry_lists_builtin_tools_and_sandbox_metadata():
    registry = build_default_tool_registry(make_settings())
    assert set(registry.names()) == BUILTIN_NAMES
    sandbox_spec = registry.get("run_code_sandbox")
    assert sandbox_spec is not None
    assert sandbox_spec.permission == "dangerous" and sandbox_spec.gate_action == "sandbox_execute"
    assert sandbox_spec.args_schema is RunCodeSandboxArgs
    assert registry.get("get_task_status").permission == "read"
    catalog = registry.catalog_text()
    assert "run_code_sandbox" in catalog and "analysis_run_workflow" in catalog
    # 内置工具不进“动态扩展工具”提示段
    assert registry.extra_prompt() == ""
    # 沙箱工具已登记为写操作并出现在系统提示中
    assert classify_tool_effect("run_code_sandbox") == "write"
    assert "run_code_sandbox" in SYSTEM_PROMPT
    assert "math" in ALLOWED_IMPORTS and "os" not in ALLOWED_IMPORTS


def test_registry_rejects_duplicates_and_supports_runtime_registration():
    registry = ToolRegistry()
    spec = build_builtin_specs()[0]
    registry.register(spec)
    try:
        registry.register(spec)
    except ValueError as exc:
        assert "已注册" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("重复注册应报错")
    registry.unregister(spec.name)
    assert registry.get(spec.name) is None


def test_plugin_directory_loads_good_plugins_and_reports_bad_ones(tmp_path):
    good = tmp_path / "word_count_plugin.py"
    good.write_text(
        textwrap.dedent(
            """
            from pydantic import BaseModel, Field
            from app.agent.tools.registry import ToolSpec

            class WordCountArgs(BaseModel):
                text: str = Field(..., min_length=1)
                uppercase: bool = False

            def count_words(runtime, text: str, uppercase: bool = False):
                value = text.upper() if uppercase else text
                return {"ok": True, "characters": len(value), "words": len(value.split()), "prompt": runtime.prompt}

            TOOL_SPECS = [
                ToolSpec(
                    name="count_text_words",
                    description="统计文本字符数与词数（测试插件）。",
                    args_schema=WordCountArgs,
                    handler=count_words,
                    permission="read",
                    category="utility",
                )
            ]
            """
        ),
        encoding="utf-8",
    )
    syntax_bad = tmp_path / "broken_plugin.py"
    syntax_bad.write_text("def register(registry):\n    raise RuntimeError('plugin boom')\n", encoding="utf-8")
    duplicate = tmp_path / "duplicate_plugin.py"
    duplicate.write_text(
        textwrap.dedent(
            """
            from pydantic import BaseModel
            from app.agent.tools.registry import ToolSpec

            class Args(BaseModel):
                pass

            def handler(runtime):
                return {"ok": True}

            TOOL_SPECS = [ToolSpec(name="get_task_status", description="重名插件", args_schema=Args, handler=handler)]
            """
        ),
        encoding="utf-8",
    )

    registry = ToolRegistry()
    original_get_status = next(spec for spec in build_builtin_specs() if spec.name == "get_task_status")
    registry.register(original_get_status)
    loaded = registry.load_plugins(tmp_path)
    assert loaded == 1 and registry.loaded_plugins == ["word_count_plugin"]
    assert len(registry.plugin_errors) == 2
    assert any("broken_plugin.py" in item and "plugin boom" in item for item in registry.plugin_errors)
    assert any("duplicate_plugin.py" in item and "重名" in item for item in registry.plugin_errors)
    # 重名插件未覆盖已有工具
    assert registry.get("get_task_status").description == original_get_status.description

    spec = registry.get("count_text_words")
    assert spec is not None and spec.source == "plugin" and spec.permission == "read"
    assert "count_text_words" in registry.extra_prompt()
    tools, tool_map = registry.build_langchain_tools(ToolRuntime(loop=_loop(), prompt="测试提示"))
    assert set(tool_map) == {"get_task_status", "count_text_words"}
    assert [tool.name for tool in tools] == ["get_task_status", "count_text_words"]
    result = tool_map["count_text_words"].invoke({"text": "hello world", "uppercase": True})
    assert result == {"ok": True, "characters": 11, "words": 2, "prompt": "测试提示"}


def test_configured_plugin_dir_loads_through_registry_factory(tmp_path):
    plugin = tmp_path / "settings_plugin.py"
    plugin.write_text(
        textwrap.dedent(
            """
            from pydantic import BaseModel
            from app.agent.tools.registry import ToolSpec

            class PingArgs(BaseModel):
                pass

            def ping(runtime):
                return {"ok": True, "pong": True}

            def register(registry):
                registry.register(ToolSpec(name="ping_tool", description="ping", args_schema=PingArgs, handler=ping))
            """
        ),
        encoding="utf-8",
    )
    settings = make_settings(agent_tool_plugins_dir=str(tmp_path))
    registry = build_default_tool_registry(settings)
    assert "ping_tool" in registry.names()
    assert registry.get("ping_tool").source == "plugin"
    assert "ping_tool" in registry.extra_prompt()
    disabled = build_default_tool_registry(make_settings(agent_tool_plugins_dir="none"))
    assert "ping_tool" not in disabled.names()
    assert set(disabled.names()) == BUILTIN_NAMES


# ------------------------------------------------------------------ sandbox


def test_sandbox_computes_with_input_data_and_returns_result_and_stdout():
    outcome = run_python_sandbox(
        textwrap.dedent(
            """
            import statistics
            values = [v for v in DATA["scores"] if v >= 60]
            print("passed", len(values))
            result = {"count": len(values), "mean": round(statistics.mean(values), 2)}
            """
        ),
        data={"scores": [55, 61, 79, 90]},
    )
    assert outcome["ok"] is True and outcome["exitCode"] == 0 and outcome["timedOut"] is False
    assert "passed 3" in outcome["stdout"]
    assert outcome["result"] == {"count": 3, "mean": 76.67}
    assert outcome["sandbox"]["isolation"] == "BEST_EFFORT_SUBPROCESS"
    assert outcome["sandbox"]["cleanEnv"] is True and outcome["sandbox"]["timeoutSeconds"] == 5.0


def test_sandbox_blocks_dangerous_imports_names_and_attributes_without_spawning():
    for code, error in (
        ("import os\nprint(os.getcwd())", "SANDBOX_IMPORT_BLOCKED"),
        ("from subprocess import run", "SANDBOX_IMPORT_BLOCKED"),
        ("print(open('data.json').read())", "SANDBOX_CALL_BLOCKED"),
        ("eval('1 + 1')", "SANDBOX_CALL_BLOCKED"),
        ("print([].__class__.__mro__)", "SANDBOX_ATTRIBUTE_BLOCKED"),
        ("def broken(:\n  pass", "SANDBOX_SYNTAX_ERROR"),
        ("", "SANDBOX_CODE_REQUIRED"),
    ):
        outcome = run_python_sandbox(code)
        assert outcome["ok"] is False and outcome["error"] == error, (code, outcome)


def test_sandbox_does_not_inherit_host_secrets_or_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("CDB_SANDBOX_SECRET", "top-secret-value")
    monkeypatch.chdir(tmp_path)
    # 代码只能看到显式传入的 DATA；导入 os/sys 会被静态拦截
    blocked = run_python_sandbox("import os\nprint(os.environ.get('CDB_SANDBOX_SECRET'))")
    assert blocked["ok"] is False and blocked["error"] == "SANDBOX_IMPORT_BLOCKED"
    outcome = run_python_sandbox("print(sorted(DATA.keys()))\nresult = DATA['n'] * 2", data={"n": 21})
    assert outcome["ok"] is True and outcome["stdout"].strip() == "['n']" and outcome["result"] == 42
    assert "top-secret-value" not in str(outcome)


def test_sandbox_runtime_error_and_timeout_are_reported_explicitly():
    failed = run_python_sandbox("print(1 / 0)")
    assert failed["ok"] is False and failed["error"] == "SANDBOX_RUNTIME_ERROR"
    assert "ZeroDivisionError" in failed["message"] and failed["exitCode"] != 0
    timed = run_python_sandbox("while True:\n    pass", timeout_seconds=1)
    assert timed["ok"] is False and timed["error"] == "SANDBOX_TIMEOUT" and timed["timedOut"] is True
    assert timed["durationMs"] < 6000


def test_sandbox_validation_limits_code_size():
    ok, error = validate_code("x = 1 + 1\nprint(x)")
    assert ok is True and error is None
    big = run_python_sandbox("x = 1\n" + "# pad\n" * 2000)
    assert big["ok"] is False and big["error"] == "SANDBOX_CODE_TOO_LONG"


def test_sandbox_tool_is_permission_gated_by_original_user_message():
    assert is_write_authorized("帮我用 Python 算一下三家药店的平均距离", "sandbox_execute") is True
    assert is_write_authorized("用沙箱跑一下这段代码", "sandbox_execute") is True
    assert is_write_authorized("不要运行代码，只解释", "sandbox_execute") is False
    assert is_write_authorized("可以运行代码吗？", "sandbox_execute") is False
    assert is_write_authorized("分析这个区域的药店覆盖", "sandbox_execute") is False

    loop = _loop()
    denied_runtime = ToolRuntime(loop=loop, prompt="分析这个区域的药店覆盖", state={})
    denied = loop._tool_run_code_sandbox(denied_runtime, code="print(1 + 1)")
    assert '"CONFIRMATION_REQUIRED"' in denied
    allowed_runtime = ToolRuntime(loop=loop, prompt="用 Python 算一下总和", state={})
    allowed = loop._tool_run_code_sandbox(allowed_runtime, code="result = sum([1, 2, 3])")
    assert '"ok":true' in allowed and '"result":6' in allowed
