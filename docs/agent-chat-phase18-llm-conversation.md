# 阶段 18：LLM 对话理解入口 + 明确当前 Agent 循环的真实边界

> 用户反馈：`我说你是谁 就开始区域解析未完成了 不能这是个对话 llm 然后分析这句话的意思 如果要分析区域就调用工具或者 skill...可能会调用多个工具 你的agent循环也做好了吗`。
> 结论先说：**上一个版本确实不是完整的“LLM 自主理解 → 自主选工具 → 多步循环”Agent；`你是谁`会落入区域解析是确定性路由的缺陷。本次修复了对话理解/闲聊回复与区域解析误路由；但严格的 LLM 驱动多工具 Agent 循环仍未完成，下面如实列出。**

## 1. 问题根因（已确认）

- 旧对话入口是**确定性白名单 + 规则路由**：只有 `hello/你好/hi...` 一小撮 `_GREETINGS` 走寒暄快路径；其他任何一句都进入 `parse_intent → resolve_region_intent ...` 分析图。
- `你是谁` 不在白名单 → 走分析图 → `RequestParser` 解析成“没有分析区域”→ `REGION_REQUIRED` → 用户看到“区域解析未完成”。
- LLM 此前只用于：`RequestParser` 把分析请求解析为结构化参数、结果解释 `ExplanationComposer` 润色；**没有“LLM 判断是闲聊还是分析并自由决定调哪个工具”的对话层**。
- 分析路径中的工具调用是**确定性 LangGraph 编排**（Planner 按规则选择白名单 Skill），不是 LLM 自主 tool-calling loop；这点之前没有讲清楚，是本次需要纠正的表述。

## 2. 本次已修：LLM 对话理解入口（Phase 18a）

### 2.1 新增 `app/agent/conversational_llm.py::ConversationalGate`

- 直接使用 `ChatOpenAI(...).invoke(messages)` 生成**自然语言回复**，不再对闲聊使用 `with_structured_output`（实测 DeepSeek 对寒暄/能力问题经常直接输出自然语言，强制 JSON 会解析失败）。
- 输入：System prompt（身份、能力、禁止编造指标/数据/不声称已建任务）+ 该会话最近 8 条闲聊历史（user/assistant）+ 当前用户消息。
- 输出：`ChatGateDecision(kind="CHIT_CHAT", reply=<LLM 原文>)` + 审计元数据（`source=LLM_CHAT, skipped=False, model, temperature=0.2, promptVersion=agent_chat_gate_v2.0.0, rawOutput, tokenUsage, attempts=1, validation=PASSED`）。
- 异常（网络/空回复）→ `kind=UNCLEAR reply=""` + 审计 `FALLBACK_TO_DETERMINISTIC`，不会抛出到主链路。
- 该入口**只读对话**：不调用高德/OSM/GIS，不写区域、不写任务、不改草稿。

### 2.2 路由顺序（`AgentChatService._try_conversational_reply`）

```
确认请求（confirm=true / “开始分析”等） → 保持原确认流程
普通问候白名单（hello/你好…） → 确定性寒暄回复（不调 LLM，保留旧快路径）
元问题（你是谁/你能做什么/你会什么/谢谢你等） → LLM 自然回复；失败/空回复则内置能力说明兜底（绝不进区域解析）
带分析线索（分析/评估/覆盖/选址/推荐/药店/半径/地图/区域/附近/km/新增/候选/大学/区/市…）→ 继续原分析图
有会话草稿 + 短参修改（三家/2/改成1000米/只分析现状…）→ 继续原分析图
其他普通对话（“那你能做什么”“谢谢，今天天气不错”“你刚才说什么”等）→ LLM 自然回复（带最近历史），失败则友好说明“未连接到对话模型”
```

- 这样 `你是谁`、`那你能做什么`、`谢谢，今天天气不错` 等不再进入区域解析；分析请求（如 `分析河南师范大学附近2km的药店`）仍进入原流程并已自动评估/自动开始。
- 无分析线索的消息即使 LLM 不可用或调用失败，也会得到“未能连接对话模型，不会把它当成区域解析”的明确回复，**不会误报区域解析未完成**；已知元问题会得到内置能力说明。
- 没有可用 LLM 时（测试环境/未配 Key），元问题走 `_META_REPLY`，普通无分析线索闲聊走 `_LLM_UNAVAILABLE_CHAT_REPLY`。
- 隐私/状态隔离：闲聊历史存 `session.chatHistory`（最近 12 条），只用于对话理解；不参与区域/参数真相，不覆盖 draft；`_save_session` 会保留该字段。闲聊回复不调用 `_finalize_turn`，不会增加分析澄清轮次、不会改任务。
- 前端：`frontend/src/stores/agent.ts::parsePrompt` 把 `parseSource === "LLM_CHAT"` 与 `SMALL_TALK` 一样处理：仅 `chat.addAssistant(resp.reply,'info')`、更新 `lastTurnAudit`，**不 applyResponse**，所以已有草稿/地图/参数保留。
- `_GREETING_REPLY` 同步更新，删除“必须确认后才开始”的过时表述（现在未指定数量且说“分析…”会自动开始）。

### 2.3 实测

API（真实 DeepSeek，`live_gate_demo3`）：

| 用户消息 | parseSource | 回复摘要 |
|---|---|---|
| 你是谁 | LLM_CHAT | “我是‘城域智脑 CityDomain Brain’，一个面向药店选址与覆盖分析的 AI 工作台助手。我可以帮你分析区域、查看药店覆盖情况、做选址推荐，或调整分析条件。你想先看哪个区域？” |
| 那你能做什么 | LLM_CHAT | “我能帮你做药店选址与覆盖分析：按区域查看现有药店覆盖、评估服务半径内的需求、给出候选选址建议，也能按你的条件调整分析…告诉我你想分析哪个区域…” |
| 谢谢，今天天气不错 | LLM_CHAT | “不客气，天气好心情也好。之后想分析哪个区域的药店覆盖或做选址推荐，随时告诉我。” |
| 你刚才说什么 | LLM_CHAT | 正确复述上一轮回复，说明带了会话历史 |

- 以上均 `supported=true`, `regionError=null`, `needsRegion=false`, `needsClarification=false`, `taskCreated=null`；`turnAudit.llm.source=LLM_CHAT`, `skipped=false`；耗时约 0.5–1.8 s。
- 浏览器 `frontend/scripts/e2e-chat-dialog.mjs`：输入“你是谁”按 Enter → 自然回复、无澄清卡、无区域解析；继续输入“那你能做什么” → 自然回复；未创建任务/未跳转；**ALL GOOD**，截图 `25-chat-identity-capabilities.png`。
- 回归：分析原句 `分析河南师范大学附近2km的药店`（REAL）仍自动评估 k=3、自动开始、真实数据（40 药店/79 锚点/316 道路/9 水系/10 桥隧）、MCLP OPTIMAL；浏览器 `e2e-henan-auto.mjs` ALL GOOD（`task_ea1c368bb571477f`）；`e2e-hello.mjs` ALL GOOD。

## 3. 还没有做到：真正的 LLM 自主多工具 Agent 循环（必须直说）

**你问“你的 agent 循环做好了吗”——严格答案：还没有完全做到。**

当前分析路径是：

```
用户消息 → 关键词/结构路由（不是 LLM 自由决定）
→ LangGraph: parse_intent(LLM 提取参数) → resolve_region_intent(Planner 规则选 region.resolve_* Skill)
→ validate_parameters → check_clarification → plan_capabilities(规则 build_analysis_tool_plan)
→ execute_tools(固定 task.create_analysis Skill) → TaskExecutor 17 节点任务图
（任务图内各节点再调 coverage/environment/candidate/optimization/explanation 等 Skill）
```

- **有多个工具/Skill 的分步调用**：区域解析、任务创建、数据获取、标准化、覆盖、环境、候选、优化、解释等；每次有 Registry 校验、skill_call 审计、预算/超时/失败披露。
- **但工具不是 LLM 自主选择的**：LLM 只负责结构化解析/解释；`Planner` 与边是后端确定性规则；没有“LLM → tool_calls → 观察 ToolMessage → LLM 再决定下一步工具 → …”的通用循环；LLM 也看不到工具中间结果后动态改变下一步（TaskExecutor 是固定 DAG）。因此不能宣称“完整 Agent 循环已完成”。

**要补齐的真正目标（下一步，尚未实现）**：

1. 以 LLM `bind_tools` / function-calling 作为 Supervisor，工具 schema 直接来自现有 SkillRegistry（region.resolve_administrative/address_buffer/use_current、task.create_analysis、必要时查询任务/结果等），或给现有 SkillRegistry 增加安全的 tool adapter。
2. `while` 循环：LLM 选 0..N 个工具 → 执行并写 `ToolMessage`/step audit → 把观察结果回灌 LLM → LLM 决定继续调工具或给出最终回复；设置 `max_tool_calls`/预算/超时。
3. 副作用保护：`task.create_analysis` 等写操作仍须通过参数校验/确认策略；工具错误显式回灌，不能伪造结果；保留确定性兜底。
4. 新增“LLM 分析意图 → 多工具调用 → 观察 → 最终回复”的真 E2E；当前本阶段只完成了对话入口与误路由修复，尚未开始上述重构。

## 4. 同时修复：OSM 在线 API 偶发 SSL EOF 重试

在重跑用户原句 E2E 时，公共 `api.openstreetmap.org` 曾偶发 `SSLError: UNEXPECTED_EOF_WHILE_READING`，表现为 REAL 任务因 OSM 无数据失败（不是代码数据造假问题，是网络瞬时失败）。已加真实数据重试，不改变“只用真实数据”：

- `Settings.osm_online_max_attempts: int = 3`（默认 3 次）
- `OsmProvider._fetch_online_bundle`：捕获 `requests.RequestException`（含 `SSLError`）→ 1s/2s 退避重试；HTTP 429/500/502/503/504 → 同样有限重试；HTTP 400 等客户端错误不重试；重试耗尽仍显式 `DATA_PROVIDER_ERROR`（不会 MOCK）。
- 单元测试 `test_osm_online_fallback_retries_transient_ssl_failure`：首次 SSLError、第二次成功 → 返回真实道路要素，调用 2 次；既有 XML 解析/缓存/bbox 限制测试继续通过。
- 重试后 `e2e-henan-auto.mjs` 用户原句再次 ALL GOOD：`task_ea1c368bb571477f`，REAL 数据集 `PHARMACY_POI AMAP 40 / DEMAND_ANCHOR_POI AMAP 79 / ROAD OSM 316 / WATERWAY OSM 9 / BRIDGE_TUNNEL OSM 10`，`AUTO_ESTIMATED 3`，MCLP OPTIMAL。

## 5. 验证（最终）

- 后端 Ruff 通过；全量 **278 passed, 1 skipped, 1491 warnings**（约 11.0 s）
  - 新增 `tests/api/test_agent_chat_conversation_gate.py` **10 项**：无 LLM 时 `你是谁` 能力兜底；LLM 门面返回身份/闲聊且不区域解析；会话历史传递；保留已有草稿并可继续确认；LLM 判 ANALYSIS 回原分析流程；UNCLEAR 回复；门面失败回退；LLM_CHAT 流式；无 LLM 普通闲聊不进区域解析；门面失败普通闲聊不进区域解析；直接自然文本回复测试。
  - 新增 `tests/providers/test_osm_amap_real_fallbacks.py` 的 SSL 重试测试（共 3 项 provider 测试）。
  - 原有 267 项 + 阶段 18 新增 11 项 = **278 passed, 1 skipped**。
- 前端：typecheck 通过、lint 0 warnings、`npm test` 10 passed、build 通过（JS **1,454.09 kB / gzip 495.17 kB**；CSS 66.69 kB / gzip 12.28 kB）。
- E2E：`e2e-chat-dialog.mjs` ALL GOOD（新脚本，截图 25）；`e2e-henan-auto.mjs` ALL GOOD（REAL，重试后 `task_ea1c368bb571477f`）；`e2e-hello.mjs` ALL GOOD。
- 服务已重启：后端 `http://127.0.0.1:8000`（job `pwsh-8ac4079ea1334970` 加载本阶段代码），前端 `http://127.0.0.1:5173/workspace`（Vite 热更新）。

## 6. 本阶段改动文件

新增：
- `backend/app/agent/conversational_llm.py`（LLM 对话入口 ChatGate；自然语言直出，不做结构化 JSON）
- `backend/tests/api/test_agent_chat_conversation_gate.py`（10 项）
- `frontend/scripts/e2e-chat-dialog.mjs`、截图 `25-chat-identity-capabilities.png`
- `docs/agent-chat-phase18-llm-conversation.md`（本文件）

修改：
- `backend/app/application/agent_chat_service.py`：ConversationalGate 接入；`_META_QUESTIONS`/`_ANALYSIS_HINTS`/`_looks_like_draft_followup`；`_try_conversational_reply`；`_append_chat_history`；`_save_session` 保留 `chatHistory`；`_small_talk_response` 支持自定义回复/来源/LLM 审计；更新 `_GREETING_REPLY`
- `frontend/src/stores/agent.ts`：`parseSource==='LLM_CHAT'` 与 `SMALL_TALK` 一样不改草稿
- `backend/app/providers/osm/client.py` + `backend/app/core/config.py`：OSM 在线 API 有限重试、`osm_online_max_attempts`
- `backend/tests/providers/test_osm_amap_real_fallbacks.py`：SSL 瞬时失败重试测试
- README / 开发/测试/最终报告：计数 267→278、阶段 18 说明；OSM 重试说明

## 7. 仍然存在的边界（如实）

- **不是严格 LLM 自主 Agent 循环**：如上 §3；LLM 目前只自主回答闲聊/元问题，分析仍需带分析线索与确定性工作流；没有 LLM 自主任意选择和串联工具的循环。`你是谁` 对话问题已修复，但“所有分析都由 LLM 自主调工具”尚未实现。
- 闲聊判断是启发式门面：带分析线索的消息（含“区域/附近/药店/…”）仍跳过 LLM 对话门面进入分析流程；只有既非元问题、又无分析线索、且不是草稿短参修改的消息才让 LLM 自由回复。所以某些含糊说法（如“帮我看看”）可能仍会进入分析澄清而不是闲聊；后续做真 tool-loop 时可统一由 LLM 判断。
- OSM API 仍依赖外网/SLA；重试只能缓解瞬时失败，无法保证公共 API 永久可用；失败仍显式报错，不使用 MOCK。
- 其余边界同前 ([阶段 17 文档](agent-chat-phase17-auto-k-real-data.md))：AREA_QUOTA_V1 是确定性默认不是全局最优；显式数量仍走确认；AMap POI 纠偏取相关度第一条（主校区）；单 Worker 内存等。
