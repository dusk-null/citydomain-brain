"""Agent 工具注册表（MCP 思路的进程内实现）。

- 每个工具是自描述 ``ToolSpec``：名字、用途、Pydantic 参数 Schema、处理函数、权限级别与来源；
- ``ToolRegistry`` 统一管理注册/注销/列举/生成 LangChain 工具与系统提示目录；
- 内置工具在 ``builtin.py`` 中声明，外部插件放在 ``plugins/*.py``（或配置目录），启动时自动发现；
- 新增工具不需要改 ``tool_loop.py``，也不会写进静态提示词：注册表会把扩展工具动态注入提示。

插件的两种写法::

    # 方式一：声明式
    from app.agent.tools.registry import ToolSpec

    TOOL_SPECS = [ToolSpec(name="my_tool", description="...", args_schema=MyArgs, handler=my_handler)]

    # 方式二：函数注册
    def register(registry):
        registry.register(ToolSpec(...))

处理函数签名：``def handler(runtime: ToolRuntime, **kwargs) -> Any``。
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

logger = logging.getLogger(__name__)

PERMISSIONS: frozenset[str] = frozenset({"read", "write", "dangerous"})


@dataclass(frozen=True)
class ToolSpec:
    """一个可被 Agent 调用的工具声明（自描述、可插拔）。"""

    name: str
    description: str
    args_schema: type[BaseModel]
    handler: Callable[..., Any]
    permission: str = "read"
    source: str = "builtin"
    category: str = "query"
    gate_action: str | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.permission not in PERMISSIONS:
            raise ValueError(f"未知工具权限级别：{self.permission}")
        if not self.name or not self.description:
            raise ValueError("工具必须有 name 与 description")


@dataclass
class ToolRuntime:
    """单次 Agent 回合的工具运行上下文（由 AgentToolLoop 创建，不跨回合共享）。"""

    loop: Any
    prompt: str = ""
    memory_key: str = ""
    state: dict[str, Any] = field(default_factory=dict)
    run_workflow: Callable[[str | None], dict[str, Any]] | None = None


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self.loaded_plugins: list[str] = []
        self.plugin_errors: list[str] = []

    # ------------------------------------------------------------- CRUD
    def register(self, spec: ToolSpec, *, replace: bool = False) -> None:
        if not isinstance(spec, ToolSpec):
            raise TypeError("register() 需要 ToolSpec")
        if spec.name in self._specs and not replace:
            raise ValueError(f"工具已注册：{spec.name}")
        self._specs[spec.name] = spec

    def unregister(self, name: str) -> bool:
        return self._specs.pop(name, None) is not None

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def names(self, *, include_disabled: bool = False) -> list[str]:
        return [spec.name for spec in self._specs.values() if include_disabled or spec.enabled]

    def specs(self, *, include_disabled: bool = False) -> list[ToolSpec]:
        return [spec for spec in self._specs.values() if include_disabled or spec.enabled]

    # ------------------------------------------------------------- prompt
    def catalog_text(self, *, include_builtin: bool = True) -> str:
        lines: list[str] = []
        for spec in self.specs():
            if not include_builtin and spec.source == "builtin":
                continue
            lines.append(f"- {spec.name}（{spec.permission}/{spec.source}）：{spec.description[:180]}")
        return "\n".join(lines)

    def extra_prompt(self) -> str:
        """动态注入提示词的扩展工具目录（内置工具已在静态提示中说明）。"""
        lines = [
            f"- {spec.name}（{spec.permission}；{spec.source}）：{spec.description[:220]}"
            for spec in self.specs()
            if spec.source != "builtin"
        ]
        if not lines:
            return ""
        return (
            "\n\n动态注册扩展工具（来自工具注册表/插件，调用规则与上方相同；写/危险工具仍需用户原始消息明确授权）：\n"
            + "\n".join(lines)
        )

    # ------------------------------------------------------------- LangChain
    def build_langchain_tools(self, runtime: ToolRuntime) -> tuple[list[Any], dict[str, Any]]:
        from langchain_core.tools import StructuredTool

        tools: list[Any] = []
        tool_map: dict[str, Any] = {}
        for spec in self.specs():
            def _invoke(_runtime: ToolRuntime = runtime, _spec: ToolSpec = spec, **kwargs: Any) -> Any:
                return _spec.handler(_runtime, **kwargs)

            _invoke.__name__ = f"tool_{spec.name}"
            tool = StructuredTool.from_function(
                func=_invoke,
                name=spec.name,
                description=spec.description,
                args_schema=spec.args_schema,
            )
            tools.append(tool)
            tool_map[spec.name] = tool
        return tools, tool_map

    # ------------------------------------------------------------- plugins
    def load_plugins(self, directory: str | Path | None) -> int:
        """扫描插件目录的 ``*.py`` 并注册；单个插件导入失败只记录，不影响其余工具。"""
        if not directory:
            return 0
        path = Path(directory)
        if not path.is_dir():
            return 0
        loaded = 0
        for file in sorted(path.glob("*.py")):
            if file.name.startswith("_"):
                continue
            try:
                module_name = f"cdb_tool_plugin_{file.stem}_{abs(hash(str(file.resolve()))) % 10**8}"
                module_spec = importlib.util.spec_from_file_location(module_name, file)
                if module_spec is None or module_spec.loader is None:
                    raise ImportError("无法创建插件模块 spec")
                module = importlib.util.module_from_spec(module_spec)
                module_spec.loader.exec_module(module)
                before_names = set(self._specs)
                register_fn = getattr(module, "register", None)
                if callable(register_fn):
                    register_fn(self)
                    # 函数式注册的插件统一标为 plugin 来源（内置工具在加载前已存在于注册表）
                    for name in [n for n in self._specs if n not in before_names]:
                        current = self._specs[name]
                        if current.source == "builtin":
                            self._specs[name] = ToolSpec(
                                name=current.name,
                                description=current.description,
                                args_schema=current.args_schema,
                                handler=current.handler,
                                permission=current.permission,
                                source="plugin",
                                category=current.category,
                                gate_action=current.gate_action,
                                enabled=current.enabled,
                            )
                else:
                    specs = getattr(module, "TOOL_SPECS", None)
                    if not specs:
                        raise ValueError("插件必须提供 register(registry) 或 TOOL_SPECS")
                    for spec in specs:
                        self._register_plugin_spec(spec)
                if not (set(self._specs) - before_names):
                    raise ValueError("插件未注册任何工具")
                self.loaded_plugins.append(file.stem)
                loaded += 1
            except Exception as exc:  # noqa: BLE001 - 单插件错误不阻断其余工具
                message = f"{file.name}: {type(exc).__name__}: {exc}"
                logger.warning("载入工具插件失败 %s", message)
                self.plugin_errors.append(message)
        return loaded

    def _register_plugin_spec(self, spec: ToolSpec) -> None:
        if not isinstance(spec, ToolSpec):
            raise TypeError("TOOL_SPECS 只能包含 ToolSpec")
        if spec.source == "builtin":
            spec = ToolSpec(
                name=spec.name,
                description=spec.description,
                args_schema=spec.args_schema,
                handler=spec.handler,
                permission=spec.permission,
                source="plugin",
                category=spec.category,
                gate_action=spec.gate_action,
                enabled=spec.enabled,
            )
        try:
            self.register(spec)
        except ValueError:
            # 插件与内置/已有工具重名时拒绝覆盖，保持内置契约稳定
            raise ValueError(f"插件工具与已注册工具重名：{spec.name}") from None


def default_plugin_dir() -> Path:
    return Path(__file__).resolve().parent / "plugins"


__all__ = [
    "PERMISSIONS",
    "ToolRegistry",
    "ToolRuntime",
    "ToolSpec",
    "default_plugin_dir",
]
