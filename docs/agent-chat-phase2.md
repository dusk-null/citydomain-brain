# 阶段 2：确认后创建任务 + Planner/工具节点（`/api/v1/agent/chat`）

> 阶段 3（前端迁移）已完成：前端主流程现已调用 `/agent/chat`（`confirm:true` 创建任务），见 [agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)。以下阶段 2 文档中“前端仍用 `/agent/parse`”为历史快照说明。

> 阶段 1（对话预解析 + 3 个区域 Skill）见 [agent-chat-phase1.md](agent-chat-phase1.md)。本阶段在它之上追加确认/任务创建；仍**未改前端**（前端继续用 `/agent/parse`），**未新增任务 SSE 事件**，也**未把全部数据/GIS/解释节点迁到对话图**（详见 §6 未完成项）。

## 1. 本阶段新增行为

1. 普通消息（`confirm=false` 且不是“开始分析/确认/执行”等确认命令）：
   - 行为与阶段 1 相同：只解析区域/参数、定位区域、回显 `confirmation_required`，**绝不创建任务**。
2. 用户确认（二选一）：
   - **按钮**：`{ "sessionId": "...", "confirm": true, "dataMode": "MOCK" }`（`message` 可省略）；
   - **文本**：`{ "sessionId": "...", "message": "开始分析", "dataMode": "MOCK" }`（支持“开始分析/开始/开始执行/确认/确认分析/确认并开始/可以开始/执行/运行/start/run”，大小写/空格/标点容错）。
3. 确认回合不重新调用 LLM/高德：直接沿用该 `sessionId` 上轮草稿（也接受请求 `context` 回传最新显式编辑），
   `parseSource="CONFIRMATION"`，`region.resolve_*` 走 `region.use_current_drawing` 复用当前区域（不重新建区域），
   然后 `plan_capabilities` 只从白名单 Registry 选 `task.create_analysis`，
   `execute_tools` 执行该 Skill → **仅调用 `TaskService.create_task`**（不在此写 GIS 算法）。
4. 成功响应：`taskCreated` 非空（`taskId/status=QUEUED/createdAt/sessionId/requestedDataMode/progress:null`）；
   `uiEvents` 在保留的 `region_resolved` 后追加 `task_created`（轻量摘要，不含 GeoJSON）与 `agent_text`；
   `skillCalls` 记录 `region.use_current_drawing` + `task.create_analysis`（`status/attempts/elapsedMs/output/error`）；
   `plannedSkills=["task.create_analysis"]`，`capabilityPlan` 记录 Registry 前置条件检查（`selected/checks/preconditions`）。
5. 任务实际执行仍由既有 **TaskExecutor + 16 节点确定性任务图**在后台完成（状态机、取消、SSE、结果/候选/图层接口不变）；
   数据来源与参数来源通过 `TaskService.create_task` 的 `analysis_config`（`USER_EXPLICIT`）与 `parsed_parameters`（`LLM_PARSED`）分开传入。
6. 任何未满足条件都不会创建任务：
   - 仍有参数澄清/缺区域（`needsClarification` 或 `needsRegion`）→ 返回澄清事件，`taskCreated=null`、`plannedSkills=[]`；
   - 无会话草稿直接发“开始分析” → 不进入确认路径，按普通消息返回缺区域/参数提示；
   - `task.create_analysis` Skill 失败（如 TaskService 抛错）→ `taskCreated=null`、`uiEvents=[…, error_card, agent_text]`、`skillCalls[-1].status="FAILED" + error`，**绝不伪装成功**；
   - 普通消息/缺参/不支持行业永不调用 `task.create_analysis`。
7. 会话保存：确认回合不覆盖 `lastMessage`（仍为最近一次真正的需求，如“分析…推荐 2 家…”/“改成只分析现状”），
   任务 `userPrompt` 使用该需求而不是“开始分析”；会话记 `lastTaskId`（内存）。数据模式取确认请求的 `dataMode`；未传时由后端 `Settings.data_mode` 兜底。

## 2. 请求 Pydantic schema（阶段 2 扩展）

`app/schemas/agent.py` 中 `AgentChatRequest` 现在为：

```python
class AgentChatRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128)
    message: str = Field("", max_length=4000)  # confirm=true 时可为空
    current_region_id: str | None = Field(default=None, alias="currentRegionId", max_length=100)
    context: AgentParseContext | None = None
    confirm: bool = False
    data_mode: Literal["REAL", "MOCK", "AUTO"] | None = Field(default=None, alias="dataMode")

    @model_validator(mode="after")
    def _require_message_or_confirm(self) -> AgentChatRequest:
        if not self.confirm and not self.message.strip():
            raise ValueError("message 不能为空（confirm=true 时可不传消息）")
        return self
```

## 3. 请求/响应示例

### 3.1 对话解析（不创建任务）

```json
{
  "sessionId": "chat_confirm_demo",
  "message": "分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米",
  "dataMode": "MOCK"
}
```

响应（节选）：
```json
{
  "success": true,
  "data": {
    "sessionId": "chat_confirm_demo",
    "parseSource": "LLM",
    "reply": "已解析区域：深圳市南山区（行政区·区/县；高德 GCJ-02 → 内部 WGS84；MultiPolygon，面积约 200.75 km²）…回复“开始分析”或点击「开始分析」确认后，才会创建并执行分析任务。",
    "regionResolved": {"regionId": "region_xxx", "regionType": "ADMINISTRATIVE", "coordinateSystem": "WGS84", "sourceCoordinateSystem": "GCJ02", "geometry": {"type": "MultiPolygon", "coordinates": "…"}},
    "parameters": {
      "newFacilityCount": {"value": 3, "source": "LLM_PARSED", "userConfirmed": false, "validationStatus": "VALID", "effectiveValue": 3},
      "serviceThresholdMeters": {"value": 800.0, "source": "LLM_PARSED", "validationStatus": "VALID", "effectiveValue": 800.0}
    },
    "needsClarification": false,
    "canConfirm": true,
    "taskCreated": null,
    "plannedSkills": [],
    "capabilityPlan": {},
    "uiEvents": [
      {"type": "region_resolved", "data": {"regionId": "region_xxx", "regionType": "ADMINISTRATIVE", "areaSquareMeters": 200750631.16}},
      {"type": "confirmation_required", "data": {"regionId": "region_xxx", "parameters": {"newFacilityCount": {"value": 3, "source": "LLM_PARSED"}, "serviceThresholdMeters": {"value": 800.0, "source": "LLM_PARSED"}}, "message": "等待用户确认后才会创建分析任务"}},
      {"type": "agent_text", "data": {"text": "…reply…"}}
    ],
    "skillCalls": [{"name": "region.resolve_administrative", "status": "SUCCESS", "attempts": 1}],
    "workflow": {"graph": "agent_conversation", "nodes": ["parse_intent", "extract_parameters", "resolve_region_intent", "resolve_parameters", "validate_parameters", "check_clarification", "plan_capabilities", "execute_tools"], "parseSource": "LLM", "warnings": []}
  },
  "requestId": "…"
}
```

### 3.2 点击确认按钮（无 message）→ 创建任务

请求（只需 sessionId + confirm；可带最新显式草稿 `context`）：
```json
{
  "sessionId": "chat_confirm_demo",
  "confirm": true,
  "dataMode": "MOCK",
  "context": {
    "regionId": "region_xxx",
    "parameters": {
      "newFacilityCount": {"value": 3, "source": "LLM_PARSED"},
      "serviceThresholdMeters": {"value": 1000.0, "source": "USER_EXPLICIT"}
    }
  }
}
```

或文本确认：
```json
{ "sessionId": "chat_confirm_demo", "message": "开始分析", "dataMode": "MOCK" }
```

响应（节选；真实冒烟和 MOCK 测试均验证）：
```json
{
  "success": true,
  "data": {
    "sessionId": "chat_confirm_demo",
    "turnId": "turn_xxx",
    "parseSource": "CONFIRMATION",
    "supported": true,
    "regionResolved": {"regionId": "region_xxx", "regionType": "ADMINISTRATIVE", "coordinateSystem": "WGS84"},
    "parameters": {
      "newFacilityCount": {"effectiveValue": 3, "source": "LLM_PARSED", "validationStatus": "VALID"},
      "serviceThresholdMeters": {"effectiveValue": 1000.0, "source": "USER_EXPLICIT", "validationStatus": "VALID"}
    },
    "canConfirm": false,
    "plannedSkills": ["task.create_analysis"],
    "capabilityPlan": {
      "registryVersion": "1.0.0",
      "preconditions": {"application_supported": true, "region_resolved": true, "analysis_plan_ready": true},
      "checks": [{"name": "task.create_analysis", "registered": true, "version": "1.0.0", "enabled": true, "satisfied": true, "missing": [], "disabledReason": null}],
      "selected": ["task.create_analysis"],
      "rejected": []
    },
    "taskCreated": {
      "taskId": "task_5f5607d428fa4ee7",
      "status": "QUEUED",
      "createdAt": "2026-12-17T10:44:25.712265Z",
      "sessionId": "chat_confirm_demo",
      "requestedDataMode": "MOCK",
      "progress": null
    },
    "uiEvents": [
      {"type": "region_resolved", "data": {"regionId": "region_xxx", "regionType": "ADMINISTRATIVE"}},
      {"type": "task_created", "data": {"taskId": "task_5f5607d428fa4ee7", "status": "QUEUED", "createdAt": "2026-12-17T10:44:25.712265Z", "sessionId": "chat_confirm_demo", "requestedDataMode": "MOCK", "progress": null}},
      {"type": "agent_text", "data": {"text": "已按确认的区域与参数创建分析任务：task_5f5607d428fa4ee7（数据模式 MOCK，状态 QUEUED）。任务正在后台执行，阶段进度由任务 SSE 推送；结果就绪后右侧面板会自动加载。"}}
    ],
    "skillCalls": [
      {"name": "region.use_current_drawing", "version": "1.0.0", "status": "SUCCESS", "attempts": 1, "error": null},
      {"name": "task.create_analysis", "version": "1.0.0", "status": "SUCCESS", "attempts": 1, "output": {"taskId": "task_5f5607d428fa4ee7", "status": "QUEUED", "requestedDataMode": "MOCK"}, "error": null}
    ],
    "workflow": {"graph": "agent_conversation", "nodes": ["parse_intent", "extract_parameters", "resolve_region_intent", "resolve_parameters", "validate_parameters", "check_clarification", "plan_capabilities", "execute_tools"], "parseSource": "CONFIRMATION", "warnings": []}
  }
}
```

### 3.3 未确认/缺参/失败不创建任务

- 缺 `newFacilityCount` 时发“开始分析”：`parseSource="CONFIRMATION"`、`needsClarification=true`、`canConfirm=false`、`taskCreated=null`、`plannedSkills=[]`、`uiEvents` 含 `clarification_required(scope=parameters)`，任务数 0。
- 无草稿直接发“开始分析”：`parseSource` 仍走普通解析（RULE/LLM），返回 `REGION_REQUIRED` 等提示，`taskCreated=null`。
- `TaskService.create_task` 抛错（测试注入 `AGENT_EXECUTION_FAILED`）：`taskCreated=null`、`uiEvents[1..]=error_card, agent_text`、`skillCalls[-1]={name:"task.create_analysis",status:"FAILED",attempts:1,error:{code:"AGENT_EXECUTION_FAILED",message:"…"}}`、无任务落库。

响应新增字段的 Pydantic schema（`AgentChatResponse`，其余字段同阶段 1）：
```python
taskCreated: dict[str, Any] | None = None
plannedSkills: list[str] = Field(default_factory=list)
capabilityPlan: dict[str, Any] = Field(default_factory=dict)
```
`uiEvents.type` 在阶段 1 五种之外新增 `task_created`；它仍是**接口响应内的 UI 事件**，不是任务 SSE 事件。任务执行阶段进度继续使用既有 17 个任务 SSE 事件（`task_started`、`clarification_required`、`coverage_analysis_completed`…），没有新增/修改后端 `EventPublisher`、前端 SSE parser 或事件契约测试。

## 4. LangGraph（阶段 2：8 节点 + 条件出口）

`app/agent/conversation/builder.py`：

```text
START → parse_intent → extract_parameters → resolve_region_intent → resolve_parameters → validate_parameters
      → check_clarification
           ├─ next_action == "execute" → plan_capabilities → execute_tools → END
           └─ 其他（await_confirmation / needs_clarification / unsupported / rejected）→ END
```

节点语义：

| 节点 | 行为 |
|---|---|
| `parse_intent` | 普通消息：复用 `container.parser.parse`（LLM 失败自动规则回退并披露）；确认回合（`confirmation_requested=true`）：不调 LLM/高德，合成 `parseSource="CONFIRMATION"` 的状态并沿用 `region_intent`。 |
| `extract_parameters` | 抽取本轮 `newFacilityCount/serviceThresholdMeters`；缺数量且上下文无有效数量时支持裸回答（`parse_bare_count`）；确认回合不抽新值，沿用上下文。 |
| `resolve_region_intent` | `ADMINISTRATIVE` → `region.resolve_administrative`；`ADDRESS_BUFFER` → `region.resolve_address_buffer`；`DRAWING_REFERENCE`（确认回合复用当前区域）→ `region.use_current_drawing`；重名无城市返回 `REGION_NOT_FOUND` 澄清，不猜测。 |
| `resolve_parameters` | 复用 `PharmacyStrategy.resolve`，上下文显式值 > 本轮解析值 > 行业默认；非法显式/解析值进入澄清、不默认覆盖；生成 `parameter_values/parameter_catalog/clarifications`。 |
| `validate_parameters` | 校验全部参数 VALID + 有效值；生成 `needs_region/can_confirm/validation_passed/reply/draft` 与 `uiEvents`（`region_resolved` / `clarification_required` / `confirmation_required` / `agent_text`）。 |
| `check_clarification` | 纯路由节点：不支持→`unsupported`；有澄清/缺区域→`needs_clarification`；未确认→`await_confirmation`；确认且校验通过→`execute`；否则 `rejected`。 |
| `plan_capabilities` | 仅 `next_action=="execute"` 时运行；只能从 `container.skills` 白名单选能力；本阶段检查并选择 `task.create_analysis`，写 `capabilityPlan/plannedSkills`。 |
| `execute_tools` | 仅执行 Planner 选中的 `task.create_analysis`；构造 `analysisConfig`（USER_EXPLICIT）/`parsedParameters`（LLM_PARSED，纯值）/`dataMode`/`userPrompt`（最近需求，不是“开始分析”）；成功产 `taskCreated` + `task_created` uiEvent，失败产 `error_card` 且不伪造成功。 |

State 新增字段（均 JSON 可序列化，仍无 GeoDataFrame/Shapely）/文件句柄/HTTP Client）：

```text
confirmation_requested: bool          task_prompt: str
requested_data_mode: str | None       next_action: str
capability_plan: dict[str, Any]       planned_skills: list[str]
task_created: dict[str, Any] | None
```
（其余字段同阶段 1 `docs/agent-chat-phase1.md §2.1`，`CONVERSATION_STATE_FIELDS` 已包含全部。）

## 5. 新增 Skill：`task.create_analysis`

模块 `app/agent/skills/task_skills.py`，在 `build_default_skill_registry()` 中注册（Registry 现共 4 个白名单 Skill）。`describe_all()` 输出同阶段 1：name/version/inputSchema/outputSchema/preconditions/dataDependencies/timeoutSeconds/maxRetries/retryPolicy/riskLevel/permissions/enabled/disabledReason。

| 字段 | 值 |
|---|---|
| name / version / enabled | `task.create_analysis` / `1.0.0` / true |
| description | 把用户已确认的区域与参数交给 `TaskService.create_task` 创建 QUEUED 异步任务；不在此执行 GIS；结果/阶段进度由既有任务执行器/任务 SSE 提供 |
| inputSchema（Pydantic `CreateAnalysisTaskInput`，`extra=forbid`） | `sessionId?`, `regionId(1..100)`, `applicationType:"PHARMACY"`, `userPrompt(1..4000)`, `dataMode: REAL|MOCK|AUTO|None`, `confirmed: Literal[True]`, `analysisConfig: dict[str, dict]`, `parsedParameters: dict` |
| outputSchema（`CreateAnalysisTaskOutput`） | `taskId`, `status`, `createdAt`, `sessionId`, `requestedDataMode`, `progress: float|None` |
| preconditions | `region_resolved`, `analysis_plan_ready`（执行前 Registry 再次检查） |
| dataDependencies | confirmed session draft；RegionService region；TaskService / TaskExecutor |
| timeoutSeconds / maxRetries / retryPolicy | 15.0 / 0 / NONE（任务状态机与终态保护；不做自动重复建任务） |
| riskLevel / permissions | MEDIUM / `write:task_store`, `submit:task_executor` |

handler 仅一行调用：
```python
task = container.task_service.create_task(
    session_id=payload.sessionId, region_id=payload.regionId, application_type=payload.applicationType,
    user_prompt=payload.userPrompt, analysis_config=payload.analysisConfig,
    data_mode=payload.dataMode, parsed_parameters=payload.parsedParameters,
)
```
不写任何 GIS/覆盖/优化算法；`confirmed: Literal[True]` + Registry 前置条件 + `check_clarification` 路由三层保证“未确认不建任务”。

### 数据来源保留（已测）

- 第一轮解析的 `newFacilityCount` 为 `LLM_PARSED`；确认时 `execute_tools` 放入 `parsedParameters` → 任务结果仍为 `source="LLM_PARSED"`、`effectiveValue=3`。
- 用户在确认 `context` 中显式改 `serviceThresholdMeters=1000`（`source=USER_EXPLICIT`）→ 放入 `analysisConfig` → 任务结果 `source="USER_EXPLICIT"`、`effectiveValue=1000`。
- `APPLICATION_DEFAULT` 不传，由 Strategy 按最新行业配置重新填默认值。
- `dataMode` 只在用户确认时传入；不传时后端 `Settings.data_mode` 兜底；REAL 失败仍显式失败，不会静默变 MOCK。

## 6. 本阶段改动文件

新增：
- `backend/app/agent/skills/task_skills.py`（`CreateAnalysisTaskInput/Output` + `register_task_skills`）
- `docs/agent-chat-phase2.md`（本文档）

修改：
- `backend/app/agent/skills/region_skills.py`：`build_default_skill_registry()` 末尾注册任务 Skill
- `backend/app/agent/conversation/nodes.py`：确认回合 `parse_intent`、`check_clarification`、`plan_capabilities`、`execute_tools`
- `backend/app/agent/conversation/builder.py`：新增 3 节点 + `route_after_check_clarification` 条件边；`CONVERSATION_NODE_NAMES` 8 项
- `backend/app/agent/conversation/state.py`：新增确认/计划/任务字段
- `backend/app/application/agent_chat_service.py`：确认回合识别（`confirm` / 确认文本）、草稿复用、任务摘要/计划字段、`lastMessage` 不被“开始分析”覆盖、`lastTaskId`
- `backend/app/schemas/agent.py`：`AgentChatRequest.confirm/data_mode`、message 可为空 + validator；`AgentChatResponse.taskCreated/plannedSkills/capabilityPlan`
- `backend/tests/api/test_agent_chat.py`：新增 5 项确认/任务/失败测试（总 16 项）
- README/开发/测试文档计数与说明（225 passed）

## 7. 启动与自测

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m pytest tests/api/test_agent_chat.py -q
```

实测结果（2026-12-17）：
- **后端全量：225 passed, 1 skipped, 754 warnings**（阶段 1 的 11 项 + 阶段 2 新增 5 项全过；既有测试无回归）。
- Ruff：`All checks passed!`。
- 真实 DeepSeek + 高德冒烟（`/agent/chat`，session `live_chat_phase2`）：
  1. `帮我分析一下河南师范大学平原湖周边 3 公里的药店，推荐 2 家，服务半径 500 米` → `parseSource=LLM`、`ADDRESS_BUFFER` 半径 3000m、区域 `河南省新乡市红旗区平原湖` 28.26 km²、`region.resolve_address_buffer SUCCESS`、`canConfirm=true`、`taskCreated=null`；
  2. 确认 `{message:"开始分析", dataMode:"MOCK"}` → `parseSource=CONFIRMATION`、`plannedSkills=["task.create_analysis"]`、`uiEvents=[region_resolved, task_created, agent_text]`、`taskCreated.taskId=task_5f5607d428fa4ee7`、`taskCreated.status=QUEUED`、`requestedDataMode=MOCK`；`skillCalls=[region.use_current_drawing SUCCESS, task.create_analysis SUCCESS]`；
  3. 轮询任务 → `COMPLETED`（有效数据模式 MOCK），`userPrompt` 仍为原始需求（不是“开始分析”），`parameters.newFacilityCount=(2, LLM_PARSED, VALID)`、`serviceThresholdMeters=(500, LLM_PARSED, VALID)`。
- 验证 **确认前没有任务**（单测断言 store task 数为 0）；确认后只有 1 个任务并跑既有确定性任务图完成。

## 8. 未完成项（下一阶段继续；仍单 Worker 内存）

- 对话图/工具注册表**尚未**实现其余 Skill：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`candidate.generate_and_score`、`optimization.solve_mclp`、`explanation.compose`；它们目前仍由既有任务执行图（TaskExecutor 内部 16 节点）执行，不在 `container.skills` 注册表内。`plan_capabilities` 目前只规划 `task.create_analysis`，不是完整 Planner。
- 对话图**尚未包含** `task/analysis`、`build_evidence`、`generate_explanation`、`post_validate` 节点；这些结果仍由既有任务图生成/校验（任务图已有证据模板/数字校验/结果输出），两图尚未统一。用户要求最终统一节点列表仍待后续阶段。
- 审计日志：尚未把 LLM 原始输出、模型名（`deepseek-chat`）、Prompt 版本、temperature/seed、token 用量、校验结果写入独立任务审计（现有任务结果已有 `parseSource`/参数来源/解释 validation/evidence；新对话图的 `skillCalls` 只在响应里，未落库）。任务元数据写入模型名/prompt 版本等仍待补。
- 解释后置校验（引用 ID 存在性、禁用表述、数值回查）目前沿用既有任务图的 `ExplanationGenerator`；新对话图未实现独立 `post_validate` 节点/审计。
- 强制超时中断、通用 Skill 重试、Token/耗时预算、State 序列化失败兜底、工具循环上限、LLM 原始输出重试计数等仍未实现（阶段 1 文档已列；本阶段新增 task Skill 仍 maxRetries=0）。
- 前端仍调用 `/api/v1/agent/parse` + `/analyses`；**尚未迁移到 `/agent/chat`**（消息类型 user/agent_text/region_card/clarification_card/task_card/error_card、uiEvents、`confirm:true` 按钮、流式回复/多轮、任务进度卡）；当前阶段 2 是后端可用、旧前端仍可用的双轨期。浏览器 E2E 未在本阶段重跑（旧 E2E 的“南山区”示例已按重名硬约束改为“深圳市南山区”，未刷新截图）。
- 仍是单 Worker 内存：对话会话草稿/`lastTaskId` 重启丢失；TaskStore/任务历史限制不变，需在 README/最终交付中披露。
- 重名行政区澄清后自动补全上一轮区域意图（如只回“深圳市”）仍未做；确认回合若区域未解析会继续澄清。
- 未新增任何任务 SSE 事件（`task_created` 只是 `/agent/chat` 的 uiEvent）；如后续新增 SSE 会同步 publisher、前端 parser、契约测试三处。
