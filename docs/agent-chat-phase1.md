# 阶段 1：`POST /api/v1/agent/chat` + 最小 LangGraph + Skill Registry 骨架

> 本文记录阶段 1 交付快照；阶段 2 已追加 `check_clarification → plan_capabilities → execute_tools`、`task.create_analysis` Skill 与确认后创建任务，见 [agent-chat-phase2.md](agent-chat-phase2.md)。

> 本轮只实现并交付**第一阶段后端**；既有 `/api/v1/agent/parse`、前端对话主入口、任务执行图、SSE 与结果页**均未改动/未迁移**，现有功能保持可运行。
> 阶段 1 中 `/agent/chat` **只解析区域/参数并返回 uiEvents，不创建任务**；任务确认/执行/解释等节点在后续阶段接入。

## 1. 新增接口与 Pydantic Schema

### 1.1 请求

`POST /api/v1/agent/chat`（与既有 `/agent/parse`、`/regions/*` 相同统一 envelope：`{success,data,requestId}`）

```json
{
  "sessionId": "chat_demo_001",
  "message": "帮我分析一下河南师范大学平原湖周边 3 公里的药店，推荐 2 家，服务半径 500 米",
  "currentRegionId": null,
  "context": null
}
```

```json
{
  "sessionId": "chat_demo_001",
  "message": "改成只分析现状"
}
```

后续轮次可只传 `sessionId + message`（服务端内存草稿沿用上轮区域与参数）；也可以回传 `context{regionId,parameters:[{value,source}],clarificationFields}` 覆盖服务端草稿。

**Pydantic 请求 schema**（`app/schemas/agent.py`）：

```python
class AgentParameterEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    value: Any = None
    source: str | None = None

class AgentParseContext(BaseModel):
    model_config = ConfigDict(extra="ignore")
    regionId: str | None = Field(default=None, max_length=100)
    parameters: dict[str, AgentParameterEntry] = Field(default_factory=dict)
    clarificationFields: list[str] = Field(default_factory=list)

class AgentChatRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)
    current_region_id: str | None = Field(default=None, alias="currentRegionId", max_length=100)
    context: AgentParseContext | None = None
```

### 1.2 响应

**Pydantic 响应 schema**（`app/schemas/agent.py`；`AgentChatService.chat` 返回前会用 `AgentChatResponse.model_validate(data).model_dump(mode="json")` 再校验一次）：

```python
class AgentUiEvent(BaseModel):
    type: str  # agent_text / region_resolved / clarification_required / confirmation_required / error_card
    data: dict[str, Any] = Field(default_factory=dict)

class AgentChatWorkflowInfo(BaseModel):
    graph: str = "agent_conversation"
    nodes: list[str] = Field(default_factory=list)
    parseSource: str | None = None
    warnings: list[str] = Field(default_factory=list)

class AgentChatResponse(BaseModel):
    sessionId: str
    turnId: str
    reply: str
    supported: bool = True
    parseSource: str | None = None
    warning: str | None = None
    warnings: list[str] = Field(default_factory=list)
    regionIntent: dict[str, Any] = Field(default_factory=dict)
    regionResolved: RegionRecord | None = None
    regionError: dict[str, Any] | None = None
    needsRegion: bool = False
    parameters: dict[str, ParameterValue] = Field(default_factory=dict)
    parameterCatalog: list[dict[str, Any]] = Field(default_factory=list)
    clarifications: list[dict[str, Any]] = Field(default_factory=list)
    needsClarification: bool = False
    canConfirm: bool = False
    draft: dict[str, Any] | None = None
    uiEvents: list[AgentUiEvent] = Field(default_factory=list)
    skillCalls: list[dict[str, Any]] = Field(default_factory=list)
    workflow: AgentChatWorkflowInfo = Field(default_factory=AgentChatWorkflowInfo)
    updatedAt: str
```

**响应示例（真实 DeepSeek + 高德冒烟，地址示例，`geometry` 大坐标仅示意省略）**：

```json
{
  "success": true,
  "data": {
    "sessionId": "live_chat_henan",
    "turnId": "turn_xxxxxxxxxxxx",
    "reply": "已解析区域：河南省新乡市红旗区平原湖（地址 + 半径 3000 米；服务端米制缓冲区 Polygon，面积约 28.26 km²；高德 GCJ-02 → 内部 WGS84）。已在地图上定位该区域。参数：推荐新增药店 2 家（LLM 解析·待确认）；服务半径 500 米（LLM 解析·待确认）。回复“开始分析”或点击「开始分析」确认后，才会创建并执行分析任务。",
    "supported": true,
    "parseSource": "LLM",
    "regionIntent": {
      "type": "ADDRESS_BUFFER",
      "name": null,
      "city": null,
      "level": "UNKNOWN",
      "address": "河南师范大学平原湖",
      "radiusMeters": 3000.0,
      "confidence": 0.9
    },
    "regionResolved": {
      "regionId": "region_64cd4957533d",
      "regionType": "ADDRESS_BUFFER",
      "geometryType": "Polygon",
      "name": "河南省新乡市红旗区平原湖",
      "city": "新乡市",
      "radiusMeters": 3000.0,
      "coordinateSystem": "WGS84",
      "sourceCoordinateSystem": "GCJ02",
      "areaSquareMeters": 28262980.41,
      "geometry": {"type": "Polygon", "coordinates": "…完整 GeoJSON 仅由 regionResolved.geometry 返回…"}
    },
    "regionError": null,
    "needsRegion": false,
    "parameters": {
      "newFacilityCount": {"value": 2, "source": "LLM_PARSED", "userConfirmed": false, "validationStatus": "VALID", "effectiveValue": 2},
      "serviceThresholdMeters": {"value": 500.0, "source": "LLM_PARSED", "userConfirmed": false, "validationStatus": "VALID", "effectiveValue": 500.0}
    },
    "parameterCatalog": [{"name": "newFacilityCount", "type": "int", "required": true, "minimum": 0, "maximum": 12, "unit": "家"}],
    "clarifications": [],
    "needsClarification": false,
    "canConfirm": true,
    "draft": {
      "regionId": "region_64cd4957533d",
      "regionIntent": {"type": "ADDRESS_BUFFER", "address": "河南师范大学平原湖", "radiusMeters": 3000.0},
      "parameters": {
        "newFacilityCount": {"value": 2, "source": "LLM_PARSED"},
        "serviceThresholdMeters": {"value": 500.0, "source": "LLM_PARSED"}
      },
      "updatedAt": "2026-12-17T…Z"
    },
    "uiEvents": [
      {"type": "region_resolved", "data": {"regionId": "region_64cd4957533d", "regionType": "ADDRESS_BUFFER", "name": "河南省新乡市红旗区平原湖", "geometryType": "Polygon", "areaSquareMeters": 28262980.41, "coordinateSystem": "WGS84"}},
      {"type": "confirmation_required", "data": {"regionId": "region_64cd4957533d", "parameters": {"newFacilityCount": {"value": 2, "source": "LLM_PARSED"}, "serviceThresholdMeters": {"value": 500.0, "source": "LLM_PARSED"}}, "message": "等待用户确认后才会创建分析任务"}},
      {"type": "agent_text", "data": {"text": "…同上 reply…"}}
    ],
    "skillCalls": [
      {"name": "region.resolve_address_buffer", "version": "1.0.0", "status": "SUCCESS", "attempts": 1, "elapsedMs": 123.4, "output": {"region": "…区域记录…", "reused": false}, "error": null}
    ],
    "workflow": {
      "graph": "agent_conversation",
      "nodes": ["parse_intent", "extract_parameters", "resolve_region_intent", "resolve_parameters", "validate_parameters"],
      "parseSource": "LLM",
      "warnings": []
    },
    "updatedAt": "2026-12-17T…Z"
  },
  "requestId": "…"
}
```

`uiEvents` 是**对话接口响应内的 UI 事件**，不是任务 SSE；本阶段没有新增任务 SSE 事件，因此无需改后端 `EventPublisher`、前端任务 SSE parser 或事件契约测试。本阶段 `uiEvents.type` 取值：`agent_text`、`region_resolved`、`clarification_required`（`data.scope=region|parameters`）、`confirmation_required`、`error_card`。后续阶段追加 `task_created` 等时再同步前端与契约。

**行政区重名澄清响应示例**（真实实测，“南山区”仅返回 1 个区名且无上级城市）：

```json
{
  "success": true,
  "data": {
    "supported": true,
    "regionResolved": null,
    "regionError": {"code": "REGION_NOT_FOUND", "message": "行政区名称“南山区”不唯一，请提供 city 或上级城市以区分（请补充上级城市或使用完整名称，例如“深圳市南山区”；不会猜测默认城市）"},
    "needsRegion": true,
    "parameters": {"newFacilityCount": {"value": 3, "source": "LLM_PARSED", "validationStatus": "VALID", "effectiveValue": 3}, "serviceThresholdMeters": {"value": 800.0, "source": "LLM_PARSED", "validationStatus": "VALID", "effectiveValue": 800.0}},
    "clarifications": [],
    "needsClarification": false,
    "canConfirm": false,
    "uiEvents": [
      {"type": "clarification_required", "data": {"scope": "region", "code": "REGION_NOT_FOUND", "message": "…不唯一…", "fields": []}},
      {"type": "agent_text", "data": {"text": "区域解析未完成：…请补充上级城市或使用完整名称…"}}
    ],
    "skillCalls": [{"name": "region.resolve_administrative", "status": "FAILED", "attempts": 1, "error": {"code": "REGION_NOT_FOUND", "message": "…"}}],
    "workflow": {"graph": "agent_conversation", "nodes": ["parse_intent", "extract_parameters", "resolve_region_intent", "resolve_parameters", "validate_parameters"], "parseSource": "LLM", "warnings": ["Skill region.resolve_administrative 执行状态 FAILED：…"]}
  }
}
```

**参数缺参/非法响应（仍由同一响应 schema）**：只缺 `newFacilityCount` 时 `parameters` 无该 key、`clarifications=[{parameterName:"newFacilityCount",…}]`、`needsClarification=true`、`canConfirm=false`、`uiEvents` 增加 `clarification_required{scope:"parameters",fields}`；LLM 解析值非法时该参数 `validationStatus="NEEDS_CONFIRMATION"`、`effectiveValue` 缺省、进入澄清，**不会静默回落默认值**；用户 `context.parameters` 中 `source=USER_EXPLICIT` 值非法时 `validationStatus="INVALID"`、`explicit_errors` 记录，同样进入澄清。

## 2. LangGraph 最小图

`app/agent/conversation/builder.py` 编译独立的 `StateGraph(AgentConversationState)`：

`START → parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters → END`

- 每个节点：`ConversationNodes.<name>(state) -> partial_state`（LangGraph TypedDict channels）。
- LLM：复用 `container.parser.parse`（LangChain `ChatOpenAI` + `with_structured_output(ParsedRequest)`，DeepSeek OpenAI 兼容接口；失败回退规则并在 `parseSource`/`warning`/`warnings` 披露）。
- 区域节点：由 `SkillRegistry.execute` 调白名单 Skill（见 §3），不在节点里写 GIS。
- 参数节点：复用 `PharmacyStrategy.resolve`（`USER_EXPLICIT > LLM_PARSED > APPLICATION_DEFAULT`）；`context_parameters` 中显式值优先，本轮的 `extracted_parameters` 覆盖同名旧值，`APPLICATION_DEFAULT` 不进入草稿保存。
- 多轮：`AgentChatService` 在进程内按 `sessionId` 保存上轮完整 `draft` + `clarificationFields` + `lastMessage`；请求带 `context` 时以请求上下文为最新。阶段 1 只保存服务端会话草稿，未接 LangGraph Checkpointer/持久化；单 Worker 重启丢草稿（已披露）。
- **阶段 1 不创建任务**：图中没有 `task.create_analysis`、`check_clarification`、`plan_capabilities`、`execute_tools`、`task/analysis`、`build_evidence`、`generate_explanation`、`post_validate`；下一阶段接入。

### 2.1 State 字段与类型（`app/agent/conversation/state.py`）

```text
session_id: str                    turn_id: str                   user_message: str
current_region_id: str | None      context_region_id: str | None   base_region_id: str | None
updated_at: str
context_parameters: dict[str, dict[str, Any]]   context_clarification_fields: list[str]
application_type: str              supported: bool                 parse_source: str
parse_warning: str | None          parsed_intent: dict[str, Any]   region_intent: dict[str, Any]
extracted_parameters: dict[str, Any]              parameter_values: dict[str, dict[str, Any]]
parameter_catalog: list[dict[str, Any]]            explicit_errors: dict[str, str]
validation_errors: dict[str, str]  clarifications: list[dict[str, Any]]
awaiting_clarification: bool       validation_passed: bool
region_resolved: dict[str, Any] | None            region_error: dict[str, Any] | None
region_reused: bool                region_skill: str | None       skill_calls: list[dict[str, Any]]
warnings: list[str]                needs_region: bool             can_confirm: bool
reply: str                         ui_events: list[dict[str, Any]] draft: dict[str, Any] | None
```

确认：State **仅含 str / int / bool / None / list / dict（及 TypedDict 标量联合类型）**；**没有** GeoDataFrame、Shapely Geometry、文件句柄、HTTP Client、Pydantic 模型实例、Provider/Container 引用。运行时依赖只在节点内部通过 `self.container` 访问（`ConversationNodes.__init__(container)`），不进入 State。`tests/api/test_agent_chat.py::test_chat_state_fields_are_serializable_contract_only` 对字段契约做了断言；响应也经 `AgentChatResponse.model_validate(...).model_dump(mode="json")` 与 `json.dumps` 验证。

## 3. Skill / Tool Registry 骨架与 3 个区域 Skill

模块：`app/agent/skills/base.py`（`SkillDefinition` / `SkillResult` / `SkillHandlerError`）、`registry.py`（`SkillRegistry`）、`region_skills.py`（3 个 Skill）。Container 启动时 `self.skills = build_default_skill_registry()`。

| Skill | 版本 | 启用 | 输入 / 输出（Pydantic） | 前置条件 preconditions | dataDependencies | timeout / retry | risk |
|---|---|---|---|---|---|---|---|
| `region.resolve_administrative` | 1.0.0 | true | `ResolveAdministrativeInput{name(1..100),city?,level:DISTRICT/CITY/PROVINCE}` → `RegionSkillOutput{region:RegionRecord,reused:false}` | `application_supported` | AMap Web Service district boundary | 30s / maxRetries=0, 由 Provider 内部有限退避 | MEDIUM |
| `region.resolve_address_buffer` | 1.0.0 | true | `ResolveAddressBufferInput{address(1..500),city?,radiusMeters:(0,50000]}` → `RegionSkillOutput` | `application_supported` | AMap Web Service geocode | 30s / maxRetries=0, 由 Provider 内部有限退避 | MEDIUM |
| `region.use_current_drawing` | 1.0.0 | true | `UseCurrentDrawingInput{regionId}` → `RegionSkillOutput{reused:true}` | `application_supported`, `current_region_available` | session/currentRegionId 已落库区域 | 5s / maxRetries=0 | LOW |

`SkillDefinition.describe()` 输出字段：`name/version/title/description/inputSchema/outputSchema/preconditions/dataDependencies/timeoutSeconds/maxRetries/retryPolicy/riskLevel/permissions/enabled/disabledReason`。`inputSchema`/`outputSchema` 为 Pydantic `model_json_schema()`，`SkillRegistry.describe_all()` 可整体导出。Registry 是**白名单**：只有 `register()` 注册过的 name 才能执行，未注册返回 `SKILL_NOT_REGISTERED`（attempts=0）。

执行链（`SkillRegistry.execute`）：白名单 → enabled → **再次检查 preconditions** → Pydantic 输入 schema 校验（extra=forbid）→ 调 handler → Pydantic 输出 schema 校验 → 记录 `SkillResult{name,version,status,attempts,elapsedMs,output,error}`。失败返回结构化 `error{code,message,details}`，**绝不伪装成功**；app 层节点把 `SkillResult.to_dict()` 写入 `skillCalls`（可审计）。

三个 handler 仅调用 Application Service：
- `region.resolve_administrative` → `container.region_service.create_administrative(name, city, level)`（内部高德 + GCJ-02→WGS84 专用纠偏 + 标准化）。
- `region.resolve_address_buffer` → `container.region_service.create_address_buffer(address, city, radiusMeters)`（地理编码转 WGS84 + 米制 CRS buffer → Polygon）。
- `region.use_current_drawing` → `container.region_service.get_region(regionId)`（只读取已落库区域，不重算几何）。
无 GIS 算法写在 Skill/节点/路由中；区域业务仍留在 `RegionService`/Provider/Domain。

**失败模式（阶段 1 已实现）**：未知 Skill（`SKILL_NOT_REGISTERED`）；未启用（`SKILL_DISABLED`）；前置条件不满足（`SKILL_PRECONDITION_FAILED`，如无当前区域使用 `use_current_drawing`）；输入 schema 非法（`SKILL_INPUT_INVALID`）；输出 schema 非法（`SKILL_OUTPUT_INVALID`）；AppError（如 `REGION_NOT_FOUND`/`INVALID_REQUEST`/`DATA_PROVIDER_ERROR`）原样以 error 返回；handler 异常（`SKILL_EXECUTION_FAILED`，显式失败不伪装成功）；重试次数=maxRetries（字段已登记；区域 Skill 为 0 次，后续数据/模型调用再启用有限重试）；超时字段已登记（阶段 1 尚未强制中断 handler，见未完成项）。参数越界（LLM 值→`NEEDS_CONFIRMATION`+澄清；USER_EXPLICIT→`INVALID`+澄清且不默认覆盖）；不支持行业→`supported=false` + `error_card`，不调用 Skill/不建任务；注入指令仍只作为文本由 Parser 解析（不调用工具/不执行外部命令）；重名行政区无上级城市→`REGION_NOT_FOUND` 对话式补充完整名称（**已移除此前“深圳默认城市”回退**，不猜测）。

## 4. 改动文件清单（阶段 1）

新增：
- `backend/app/agent/skills/__init__.py`、`base.py`、`registry.py`、`region_skills.py`
- `backend/app/agent/conversation/__init__.py`、`state.py`、`nodes.py`、`builder.py`
- `backend/app/application/agent_chat_service.py`
- `backend/tests/api/test_agent_chat.py`（11 项）
- `docs/agent-chat-phase1.md`（本文档）

修改：
- `backend/app/schemas/agent.py`：新增 `AgentChatRequest`、`AgentUiEvent`、`AgentChatWorkflowInfo`、`AgentChatResponse`（既有 `AgentParseRequest` 等不动）
- `backend/app/api/v1/agent.py`：新增 `POST /agent/chat`；原 `/agent/parse` 保留
- `backend/app/infrastructure/container.py`：组装 `skills`、`agent_chat`
- `backend/app/agent/rule_parser.py`：抽出 `parse_bare_count`（新图与旧 `/agent/parse` 共用）
- `backend/app/agent/region_parser.py`：抽出 `normalize_admin_intent`（新图使用）
- `backend/app/application/agent_parse_service.py`：复用 `parse_bare_count`；**移除深圳默认城市回退**（重名无上级城市必须澄清）
- 文档：`README.md`、`docs/implementation-notes.md`、`docs/development-report.md`、`docs/test-report.md`、`docs/demo-script.md`（同步重名硬约束）；`frontend/scripts/e2e-mock.mjs` 示例 prompt 改为“分析深圳市南山区…”（前端实现本身本阶段未改）

## 5. 启动与自测

```powershell
# 后端（单 Worker）
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 静态检查 + 全量测试
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests -q
# 仅阶段 1 新测试
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat.py -q

# 手工冒烟（PowerShell）
$body = @{ sessionId='demo_chat'; message='帮我分析一下河南师范大学平原湖周边 3 公里的药店，推荐 2 家，服务半径 500 米' } | ConvertTo-Json
$r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/agent/chat -ContentType 'application/json' -Body $body
$r.data.reply; $r.data.uiEvents; $r.data.skillCalls
# 第二轮（同一 sessionId，不传 context）：沿用上一轮区域/参数
$body2 = @{ sessionId='demo_chat'; message='改成只分析现状' } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/agent/chat -ContentType 'application/json' -Body $body2
```

### 实测结果（2026-12-17）

- Ruff：`All checks passed!`
- 后端全量：**220 passed, 1 skipped, 667 warnings**（新增 11 项全通过；既有 209 项无回归）。
- 真实 DeepSeek + 高德冒烟（`/agent/chat`）：
  - `帮我分析一下河南师范大学平原湖周边 3 公里的药店，推荐 2 家，服务半径 500 米` → `parseSource=LLM`，`regionIntent=ADDRESS_BUFFER address=河南师范大学平原湖 radiusMeters=3000`；`region.resolve_address_buffer` SUCCESS，返回 `河南省新乡市红旗区平原湖` Polygon 28.26 km²；参数 `newFacilityCount=2 (LLM_PARSED)`、`serviceThresholdMeters=500 (LLM_PARSED)`；`uiEvents=[region_resolved, confirmation_required, agent_text]`；`canConfirm=true`；**未创建任务**；`workflow.nodes` 为 5 个最小节点。
  - `分析南山区药店覆盖，推荐 3 家，服务半径 800 米` → `regionResolved=null`、`regionError=REGION_NOT_FOUND`（不唯一）、`needsRegion=true`、`canConfirm=false`、`skillCalls[0].status=FAILED`；`uiEvents=[clarification_required(scope=region), agent_text]`，不猜测默认城市。
- 服务端运行：`http://127.0.0.1:8000`（单 Worker，内存 TaskStore/会话草稿；重启丢状态）；前端既有 `http://127.0.0.1:5173/workspace` 未改仍可用。

## 6. 未完成项（后续阶段，不在阶段 1 伪实现）

- LangGraph 后续节点：`check_clarification → plan_capabilities → execute_tools → task/analysis → build_evidence → generate_explanation → post_validate`；阶段 1 图到 `validate_parameters` 结束。
- `POST /agent/chat` 的确认动作/`task_created` uiEvent/复用 `TaskService.create_task`（只在用户确认后创建任务）；阶段 1 只返回 `canConfirm` 与 `confirmation_required`。前端仍调用 `POST /agent/parse`，尚未迁移到 `/agent/chat`；消息类型（user/agent_text/region_card/clarification_card/task_card/error_card）与流式回复也未迁移。
- 其余 Skill：`map.locate_region`、`data.fetch_*`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`candidate.generate_and_score`、`optimization.solve_mclp`、`task.create_analysis`、`explanation.compose`（以及它们的前置条件/启用策略/技能契约测试）。
- 多轮待补充区域意图的合并（如只回复“深圳市”补全上一轮“南山区”）；当前重名澄清后需用户给出完整名称（如“深圳市南山区”），阶段 1 不猜测/不自动拼接。
- 强制超时中断（`timeoutSeconds` 已登记但同步 handler 尚未中断）、通用数据/模型 Skill 的有限重试（`maxRetries` 已登记，区域 Skill 为 0）、Token/耗时预算、LLM 原始输出与 token 用量审计落库、State 序列化失败兜底、工具循环上限、解释数值回查/禁用词 post_validate 等失败模式（部分已有任务执行图的后置校验，但对话图未接 `post_validate`）。
- 新增任务 SSE 事件（本阶段无新增 SSE；后续如增加 `task_created` 等，会同步后端 publisher、前端 parser、契约测试三处）。
- 浏览器端到端迁移与截图刷新（阶段 1 不改前端；`e2e-mock.mjs` 的示例 prompt 因重名硬约束改成完整“深圳市南山区”，其余旧 E2E 仍基于 `/agent/parse`，未在本阶段重跑）。
- 会话草稿内存/LRU 上限与多 Worker 持久化（MVP 仍单 Worker 内存，重启丢失，单用户演示可接受）。
