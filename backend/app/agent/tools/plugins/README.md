# Agent 工具插件目录

放在本目录下的 `*.py` 会在服务启动 / 构建工具循环时自动被发现并注册；不需要改 `tool_loop.py` 与系统提示词，注册表会把插件工具自动注入模型可见的工具目录与执行计划。

## 写一个插件（两种方式任选）

方式一：声明式 `TOOL_SPECS`

```python
from pydantic import BaseModel, Field
from app.agent.tools.registry import ToolSpec


class WordCountArgs(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000, description="要统计的文本")


def count_words(runtime, text: str):
    # runtime.loop   -> AgentToolLoop（可复用权限门、查询服务等）
    # runtime.state  -> 本轮工具循环状态（resolved_region_id / pipeline_summary 等）
    # runtime.prompt -> 用户本轮原始消息（写操作授权只从它做确定性判断）
    return {"ok": True, "characters": len(text), "words": len(text.split())}


TOOL_SPECS = [
    ToolSpec(
        name="count_text_words",
        description="统计一段文本的字符数与词数（示例插件）。",
        args_schema=WordCountArgs,
        handler=count_words,
        permission="read",
        category="utility",
    )
]
```

方式二：函数注册

```python
def register(registry):
    registry.register(ToolSpec(...))
```

## 约定与安全

- `handler(runtime, **kwargs)` 返回值可以是 dict 或 JSON 字符串；建议返回 `{"ok": True, ...}`，失败返回 `{"ok": False, "error": "...", "message": "..."}`，工具循环会把 `ok=false` 当作语义失败并触发重规划。
- `permission`：`read` 只读；`write` / `dangerous` 有副作用。需要在调用前做权限门时，给 `gate_action` 填 `app/agent/security.py` 中已登记的动作键（例如 `sandbox_execute`、`export_report`），工具循环会在执行前用**用户原始消息**做确定性授权判断；未授权的调用不会执行处理函数。
- 不要与内置工具重名（会被拒绝）；单个插件加载失败只记录 `plugin_errors`，不影响其他工具与服务启动。
- 通过环境变量 `AGENT_TOOL_PLUGINS_DIR` 可指向其他目录；设为 `none`/`off`/`-` 关闭插件加载。
- 沙箱类插件请复用 `app/agent/sandbox.py` 的受限子进程模式，不要把 `eval`/`exec` 直接跑在宿主进程里。
