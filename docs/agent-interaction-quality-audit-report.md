# CityDomain Brain V3.1 — Agent 全链路交互质量审计与自动化回归体系报告

审计基线：`277c5d3 fix(agent): persist multi-turn map location disambiguation`

本阶段不是再补若干关键词，而是先按真实生产调用链定位**跨轮状态没有唯一真相、短回复被无上下文重解析、草稿修改没有服务端确认快照、前端本地校验绕过后端**这几类系统性缺陷；随后建立可重复的多轮场景/意图矩阵/状态一致性/完整前端 E2E 门禁，并修复被测试与探针确认的确定性缺陷。

---

## 一、审计范围、真实调用链与代码证据

### 1.1 完整消息生命周期

```text
用户输入
  → frontend/src/components/chat/ChatComposer.vue / RegionConfirmCard.vue / AgentClarificationCard.vue
  → frontend/src/stores/agent.ts
       parsePrompt() / startAnalysis() / setParameter() / answerClarifications()
       buildContext() → { regionId, parameters(source/value), clarificationFields }
  → frontend/src/api/agent.ts chatWithAgentStream()
  → POST /api/v1/agent/chat 或 /api/v1/agent/chat/stream
  → backend AgentChatService._prepare_turn()
       previous_draft = AgentSession.draft
       confirmation_requested → AgentSessionService.consume_pending_confirmation()
       context_parameters = req.context ?? previous draft
       built initial_state
  → pending map interaction check / deterministic MAP_LOCATION / draft-update check
       （本轮新增：detect_draft_update；取消/缺值/非法范围在此显式处理）
  → Agent loop（可关闭）或 Conversation Graph
       parse_intent → extract_parameters → resolve_region_intent
       → resolve_parameters → validate_parameters → check_clarification
       → plan_capabilities → execute_tools（仅确认后 task.create_analysis）
  → Application Services
       RequestParsingService / ParameterGovernanceService
       RegionService / AgentSessionService / TaskService
  → Domain
       ParsedRequest / ParameterValue / RegionRecord / facility_count / MCLP
  → Providers（AMap 地理编码/行政区/POI；测试中确定性替身）
  → 状态持久化
       AgentSession payload（draft / pendingConfirmation / pendingInteractions /
       chatHistory / turnAuditLog）
       task store / result / candidates / SSE events
  → SSE agent_progress / agent_result 或 agent_error
  → AgentStore.applyResponse() → Pinia stores
       agent.draft / confirmationToken / draftVersion
       regionStore.current / mapStore.focus/fitRequest
       taskStore.task/result/candidates
  → 地图组件 / RegionConfirmCard / AgentClarificationCard / 结果组件
```

### 1.2 状态存放位置与生命周期（审计后）

| 状态 | 权威位置 | 生命周期 | 是否跨轮 | 备注 |
|---|---|---|---|---|
| sessionId | 前端 sessionStorage `cdb_agent_session_v1`；请求字段 | 标签页会话 | 是 | 只作索引；不是地点/参数真相 |
| AgentSession.draft | 后端 AgentSessionStore（默认 SQLite `agent_sessions.payload`） | 确认/取消/覆盖前 | 是 | 本轮增加 `regionResolved` 服务端快照（radius/centroid/geometry/area/name/source等） |
| AgentSession.pendingConfirmation | 后端同一 payload | 确认消费/新草稿/过期 | 是 | 一次性、过期校验；本轮新增 `draftFingerprint`（regionId+规范化有效参数/来源）绑定 |
| AgentSession.pendingInteractions | 后端同一 payload | PENDING→RESOLVED/CANCELLED/EXPIRED | 是 | 地点消歧；TTL/claim/租约；与 confirmation 独立 |
| AgentSession.chatHistory | 后端同一 payload | 最近12条 | 是 | 仅闲聊/LLM 对话理解；**不是地点/参数/草稿真相** |
| AgentSession.turnAuditLog | 后端同一 payload | 最近50轮 | 是 | 审计 |
| LangGraph Conversation State | 每轮新 dict → graph.invoke/stream | 单轮 | 否 | 不启用 checkpointer；跨轮来自 AgentSession，不是图内存 |
| 任务执行图 TaskWorkspace/checkpoint | task_store / SQLite task_checkpoints | 任务生命周期 | 任务内 | 与对话草稿独立 |
| SelectedLocationContext | 前端 geolocationStore + sessionStorage `cdb_selected_location_v1` | 24h；显式更新 | 是 | MAP_POI / ADDRESS / BROWSER_GPS；不伪造 `position` |
| mapStore.focusLocation | 前端 mapStore + sessionStorage | 地图操作/刷新 | 是 | 只由 `map_fly_to` 或显式 focus 更新 |
| regionStore.current | 前端 regionStore + sessionStorage `cdb_region_current_v1` | 区域变化/刷新 | 是 | 由 regionResolved/new/clear 同步 |
| AgentStore.draft/token/messages | 前端 Pinia 内存 | 页面刷新丢失 | 否 | 仅显示/提交当前快照；后端凭据校验为准 |
| taskStore.result/candidates | 后端 result/candidate store；前端 taskStore | 任务结束/重新加载 | 是 | `/tasks/:id` 刷新从后端恢复 |

### 1.3 关键审计发现（按风险排序）

#### P0 — “1km吧”等短参数回复被无上下文重解析，旧草稿原样返回（已修复）

证据：

- `agent_chat_service.py:_prepare_turn` 原只恢复 `context_parameters` / `regionId`，普通轮未把 previous draft 的 `regionIntent` / resolved region context 传入解析；
- `agent/conversation/nodes.py:parse_intent` 调用 `request_parsing.parse(prompt)`，只传当前短句；`agent/llm.py` prompt 也只有当前 prompt；
- `agent/rule_parser.py:_extract_threshold/_extract_count` 不认识裸 `1km吧 / 500米 / 3000米`；`region_parser.py` 只在附近/中心/当前位置句式下生成缓冲区；
- `agent/conversation/region_stage.py` 对 `regionIntent=NONE` 只走 `region.use_current_drawing`，不会改变半径；
- 探针（修复前）：2km USER_LOCATION 草稿 → `1km吧` → parseSource=RULE、regionId 不变、radius=2000、area=12,566,324.63、token 虽轮换但草稿仍是旧值；
- `数量3` / `数量0` 因 `parse_bare_count` 只允许裸数字/量词而不允许 `数量` 前缀且治理只在 AUTO/INVALID 时覆盖，旧 count 不更新；
- `同时把半径和数量改成1000米和3家` 会把 1000 当 count（之后 count 校验失败），且不能同时更新 radius/threshold；
- `修改服务半径` 无值语法不报澄清，旧草稿原样成功。

#### P0 — 草稿只保存 regionId，LLM/ToolLoop 看不到真实 buffer；区域变化不会自然触发重算

证据：

- `nodes.py:validate_parameters` 原 draft 只有 `{regionId, regionIntent, parameters, updatedAt}`；无 `regionResolved`；
- `agent_chat_service.py:_loop_session_context` 原来读取 `draft.get("regionResolved")` 永远为空；
- `RegionService` 只有 `create_address_buffer/create_user_location_buffer`，没有基于既有中心重新缓冲的不可变 resize 操作；
- 因此即使 LLM 猜对“1km”，也可能只改 `serviceThresholdMeters` 而不重建 Polygon/面积；草稿/地图/权限 Token 不同步。

#### P0 — confirmationToken 只绑定 regionId，不绑定参数/草稿快照（已修复）

证据：

- 原 `pendingConfirmation = {token, regionId, createdAt, expiresAt}`；
- `AgentSessionService.consume_pending_confirmation` 只校验 token/过期/regionId，允许确认请求用客户端 `context.parameters` 改参数（旧测试甚至固化了这一不安全行为）；
- 前端 `setParameter()` 只改本地 `draft.parameters`，不清旧 token；`startAnalysis()` 用旧 token + 新 context；
- `confirm=true` 同时带 `message=编辑文本` 时解析被确认分支完全跳过，旧草稿被旧 token 授权。

#### P0 — 前端澄清卡只改本地，不可能得到新 Token（已修复）

证据：

- `AgentClarificationCard.vue:submit() → answerClarifications()` 原只调用本地 `setParameter`；
- `canConfirm` 要求 `confirmationToken` 非空，而澄清轮后端 `can_confirm=false` 不签 token；
- 点击“确认补充/只分析现状”后卡片消失，但按钮一直禁用，只能让用户再发自然语言。

#### P0/P1 — 过期待处理地图交互永久劫持之后的分析参数回复（已修复）

证据：

- `_prepare_turn` 无 active 时读取 latest EXPIRED；
- `_resolve_pending_map_turn` 对“非新分析”的 `三家` 等返回 `MAP_LOCATION_PENDING_EXPIRED`；
- 过期记录持续保留为 latest，导致新分析草稿之后 `三家` 无法更新 count。

#### P1 — 慢 Provider 搜索超过 claim 租约，自己的成功结果被清理（已修复）

证据：

- `claim TTL=30s`（`config.py`）而 AMap timeout/retry 最长可超 30s；
- `update_map_pending_from_search/resolve_map_pending` 先 `_expire_stale_in_session` 无条件清过期 claim，再比较 claimId → 返回 None；无竞争者也会 SUPERSEDED；
- 修复：`_expire_stale_in_session(..., preserve_claim_id=caller_claim_id)`，OWN 过期 lease 的迟到完成仍生效；如果过期后有新 claim 接管，旧 claimId 仍失败，fence 不被绕过。

#### P1 — 前端确认与解析并发/迟到响应覆盖（部分修复）

证据：

- 原 `promptRequestSequence` 只在 MAP_LOCATION 分支检查，普通 parse/confirm 响应都无条件 apply；
- `RegionConfirmCard.startDisabled` 原不含 `agent.parsing`，`startAnalysis()` 不挡 parsing；旧确认卡可在新编辑在途时确认旧快照；
- 修复：`canConfirm` 在 parsing 时为 false；`startAnalysis`/`parsePrompt` 互斥（starting/parsing）；parsePrompt 所有普通响应在 apply 前做 requestSequence 最新检查；startAnalysis 也参与 requestSequence；确认失败 `CONFIRMATION_*` 清本地 token 并要求重新预览；A 成功确认时旧 `DRAFT_CANCELLED` 清 token/draft/region。

#### P1 — 建议新增数、候选池、MCLP 选中数、报告文案不一致（已修复）

证据（真实探针，USER_LOCATION 2km→1km→count=2→确认）：

```text
parameters.newFacilityCount = 2
候选池 candidateCount = 4
optimization.status = NO_UNMET_DEMAND
optimization.k = 2
optimization.selectedCount = 0
selectedFacilityCount = 0
suggestedFacilityCount = 2（LLM_PARSED）
selectionShortfall = 2
summary（修复前）: “业务建议新增数量为 2 家，未生成候选点（候选点 4 个）...实际选中0个”
CandidateList（修复前）: “业务建议新增 2 家 · 实际候选点 4 个 · MCLP 实际选中 0 个”
```

这是确定性业务语义矛盾：

- “业务建议”是 2 家但 MCLP 没有选点；
- 文本说“未生成候选点”但候选池实际 4 个；
- 前端“建议新增数量=业务建议”显示 2，MCLP 推荐行显示 0/2，用户无法知道哪个是建议。

修复：

- 保留用户/LLM **请求预算**在 `parameters.newFacilityCount`、`requestedFacilityCount`、`optimization.k`；
- 当 MCLP 状态属于 `NO_UNMET_DEMAND / NO_COVERAGE_GAIN / NO_CANDIDATES` 且选中 0 时：
  - `suggestedFacilityCount = 0`；
  - `suggestedFacilityCountSource = RECONCILED_NO_SELECTED_FACILITY`；
  - rationale 明确“请求预算 N 家，实际选中 0（selectionShortfall=N），业务建议校正为 0 家”；
- 报告文案改为“请求新增预算 N 家，业务建议新增数量为 0 家，候选点池 X 个，MCLP 状态…，实际选中0个（selectionShortfall=…）”，不再说“未生成候选点”；
- 前端 CandidateList 显式区分：业务建议 / 请求预算 / 候选点池 / 实际选中，说明候选池仅供诊断；
- 当 MCLP 有解时：`selectedCandidateIds（candidates/result/optimization 三处一致）`、`selectedCount = selectedFacilityCount = requestedFacilityCount = k = 2`，候选池可大于 k，测试断言逐一校验。

#### P1 — 确定性 draft-update 语法缺口（已修复）

- 裸数量前缀 `数量3 / 数量0`、裸 `0 / 三家` 覆盖显式/LLM count；
- 多参数自然句 `同时把半径和数量改成1000米和3家`、`1km，3家吧`、`服务半径1000米，新增2家`；
- `修改服务半径` 无值应澄清且**不破坏旧草稿/旧 Token**；
- `取消修改` 原无任何路径；现契约：取消当前未确认草稿/修改，原子清 draft/pendingConfirmation、旧 Token 失效、无任务；
- `把半径改成1000米并确认` 或 `confirm=true+编辑文本`：修改不会在同一确认回合被偷偷执行；前者只返回新草稿/新 Token（需再确认），后者 `CONFIRMATION_STALE` 拒绝，原 Token/草稿不变；
- 区分 `1km吧`（既有 buffer 的**分析范围半径**→重建 Polygon/面积）与 `服务半径/覆盖半径/半径改成1000米`（**药店服务阈值参数**，Polygon 不变）；前端清楚展示。

#### P1 — MAP_LOCATION 变更表达清洗缺口（已修复）

- `以后以某地作为分析中心` 曾把“以后以”带进 Provider 查询；
- `查看某地在哪里` 曾把“查看”带进查询；
- `将地图中心设到某地` 未命中；
- 修复 `map_location_service._clean_location_query` 与 `_REASSIGN_VERBS` 泛化处理（无地点硬编码）。

#### P1 — 待处理地图消歧期间“重新定位到某地”被误判为真实 GPS（已修复）

- `_pending_followup_relation` 原先判 `requires_real_browser_gps` 再看 `parse_map_location_command`；
- `重新定位到青石镇` 因包含“重新定位”被判 BROWSER_GPS，绕过地点命令；
- 顺序改为：取消 → 显式 MAP_LOCATION 命令（user_current 才 GPS）→ 真实 GPS → 新分析；
- 测试：pending 中点“重新定位到玄州县青石镇” → 旧 pending CANCELLED `SUPERSEDED_BY_NEW_MAP_LOCATION`、新 MAP_LOCATION、无 BROWSER_GPS 事件、无任务。

#### P0 — 真实用户复现：“分析1km以内的药店分布”仍显示2km，“我说的不是1km吗”只改服务阈值（已修复）

用户真实日志（2026-12-21）：

```text
定位到张雷村 → 候选选择张雷村民委员会 → 已定位 MAP_POI
用户：分析1km以内的药店分布
修复前：张雷村民委员会附近 2000 米，面积 12.56 km²
用户：我说的不是1km吗
修复前：区域仍是 2000 米/12.56 km²，只把服务半径改为 1000 米，
        并把 AUTO 数量从3重算为2
```

根因（两层）：

1. **初始隐式范围丢失**：`region_parser.rule_parse_region("分析1km以内的药店分布")` 返回 `NONE`，
   它只识别“当前位置附近1km”等带地点/位置短语的半径；LLM 路径也没有把“1km以内”与已有
   selected-location context 绑定，最终沿用了旧草稿/默认 2000m 缓冲区；
2. **纠正句被错误归层**：用户说“我说的不是1km吗”时没有触发 `detect_draft_update`，无上下文解析
   把它当作 `serviceThresholdMeters=1000`，所以 Polygon/面积/半径仍为2000m，服务阈值却变1000。

修复：

- `domain/parsing.extract_implicit_location_range` 识别带范围后缀的隐式距离
  `1km以内 / 1000米内 / 3公里范围内`，排除“服务半径/覆盖半径/服务阈值/覆盖阈值/半径/阈值”；
- `rule_parse_region` 在没有更明确行政区/地址/当前位置时，把隐式范围解析为
  `USER_LOCATION + radiusMeters`；坐标只能来自通过校验的 selected-location context / browser location；
- `ConversationNodes.parse_intent` 对 LLM/RULE 返回 `NONE/USER_LOCATION` 的隐式范围统一覆盖为
  `USER_LOCATION` 对应半径，避免生产 LLM 返回旧草稿/错误默认值；
- 带隐式范围的请求跳过不稳定的 LLM tool loop，直接走确定性 Graph；
- `agent_draft_updates` 纠正句 `我说的不是1km吗 / 不是1km吗 / 我是说1km / 我指的是1km`：
  有既有 buffer 草稿时改变**分析范围半径**（重建 Polygon/面积），服务阈值保持默认800；
  带“服务半径不是1000吗”仍按服务阈值处理；`1km以内` 也可直接作为草稿范围纠正；
- 新增 `tests/interaction/test_implicit_range_regressions.py` 7 个测试覆盖：
  - selected MAP_POI + “分析1km以内…” → 1000m、面积≈3.14 km²、服务阈值默认800、名称正确；
  - 旧2km草稿 + 新选中地点 + “分析1km以内…” → 不复用旧 regionId，新1000m区域、area约1/4、新 Token；
  - “我说的不是1km吗 / 不是1km吗 / 我是说1km / 我指的是1km” → 重建1000m Polygon，不是只改服务阈值；
  - “分析1km以内…服务半径500米” 同时正确得到区域1000m + 服务阈值500m。

#### P1 — 真实用户复现：“定位到回辉县的锦绣公馆”直接 NOT_FOUND，没有容错尝试（已修复）

用户把“辉县”打成了“回辉县”，AMap 按原串没有结果，系统直接返回
“没有找到…请补充更完整省/市/区”，没有任何可操作的候选。这是真实输入错字下的可用性缺陷，
不是简单要求用户重新输入。

修复（通用、无地点硬编码）：

- `map_location_service._location_fallback_queries`：仅当原始 Provider 搜索为空且查询是
  “行政区 token + 的 + 地点名”（或无“的”但可切出行政区前缀）时，生成有限重试：
  1) 最后一个行政区 token 去掉首字符（“回辉县”→“辉县”），保留父级 token；
  2) 仅 POI 名（如“锦绣公馆”）；
  最多 2 次重试，不生成任何地名/坐标，不无限猜测；
- 重试仍由真实 AMap Place Search 返回结果；**任何 fallback 结果都强制进入显式候选选择**
  （即使只有1个结果也不自动 fly），并在回复/事件里明确披露：
  “没有找到原文…可能行政区名称有误，已尝试‘辉县的锦绣公馆’并找到以下地点，请确认：”；
- `map_choice_required` 增加 `searchQuery / fallback / searchNote` 审计字段；
- 原文能搜到时绝不触发 fallback；无行政区结构/仍无结果时仍返回原 NOT_FOUND；
- 真实后端 + AMap 验证：原串 `回辉县的锦绣公馆` 返回5个辉县市真实候选（花园锦绣公馆、锦绣公馆2期等），
  文案明确“已尝试‘辉县的锦绣公馆’”，不自动锁定任何候选，无任务。
- 新增 `tests/interaction/test_map_location_typo_fallback.py` 5 个测试：单候选/多候选 fallback 都需用户确认、
  ordinal 选择才 fly、无“的”查询也可 fallback、原文成功不调用 fallback、无关 NOT_FOUND 不扩展搜索。

#### P1 — 真实用户复现：“分析辉县锦绣花园1km的药店”标题显示“东门南100米”，被误认为半径100米（已修复）

用户真实日志（19:15）：

```text
用户：分析辉县锦绣花园1km的药店
修复前区域标题/卡片名称：
  河南省新乡市辉县市花园锦绣公馆东门南100米锦绣公馆樊文花
  地址 + 半径 1000 米（区域实际半径/providers 1000m，面积约3.14km²）
参数：服务半径 1000 米（LLM 解析）
```

根因：

1. `RegionService.create_address_buffer` 把高德 `formatted_address` 直接作为区域 `name`；
   高德该地址串包含“东门南**100米**”的门址描述，于是确认卡标题出现100米，和1km半径并列造成误解；
2. 输入“地址 + 1km + 的药店”属于地址缓冲区，但无上下文 LLM 把同一个1km同时填进了
   `serviceThresholdMeters`，导致药店服务半径也从默认800被误升为1000；
3. 规则解析没有覆盖无“附近/以内”的 `地址 + 1km + 的药店` 简写。

修复：

- `RegionService.create_address_buffer`：区域标题改为用户原地址 + 范围
  `f"{address}附近 {radius:g} 米"`；高德 formatted_address 保留在独立字段
  `formattedAddress`，不再覆盖用户可读标题；
- `format_region_reply` 地址分支明确写“分析范围半径 1000 米”与单独的“高德解析地址：…”；
- `RegionConfirmCard` 新增“分析范围半径 1000 米（区域边界）”和“高德解析地址”两行；
  地址串里的“东门南100米”只在“高德解析地址”里出现，不再被当作半径；
- `region_parser` 新增 `地址 + 1km + 的药店` 简写解析（无附近/以内）；
- `domain/parsing.has_explicit_service_radius` + `parse_intent` 后校验：没有“服务半径/覆盖半径/
  半径/阈值…”明确措辞时，丢弃 LLM 误填的 `serviceThresholdMeters`，保持行业默认800；
- 真实后端 + AMap 验证（修复后）：

```text
用户：分析辉县锦绣花园1km的药店
parseSource=LLM, taskCreated=null
region.name = 辉县锦绣花园附近 1000 米
region.radiusMeters = 1000.0
region.areaSquareMeters = 3,140,331.16
region.formattedAddress = 河南省新乡市辉县市花园锦绣公馆东门南100米锦绣公馆樊文花
参数：服务半径 800 米（行业默认）；推荐新增 1 家（AUTO）
回复明确：“分析范围半径 1000 米；高德解析地址：…东门南100米…”
```

- 新增 `tests/interaction/test_address_range_display_regressions.py` 4 个测试：标题使用用户地址、
  高德地址独立保存、100米门址不改变数值半径、1km不被误写为服务阈值、显式“服务半径500米”仍保留。

#### P0 — 真实用户复现：“分析当前位置的500米以内的药店分布”被要求重新补充半径和数量（已修复）

用户日志（次日 08:43）：已选择 MAP_POI 花园锦绣公馆后发送：

```text
用户：分析当前位置的500米以内的药店分布
修复前：区域解析未完成：已识别你的当前位置，还需要分析范围半径
        + 还需要补充 newFacilityCount 澄清卡（区域未解析导致 AUTO 数量无法计算）
```

根因（两层）：

1. `_USER_LOCATION_RADIUS_PATTERNS` 第一分支用 `[^。；;，,的]{0,16}?`，
   **排除了“的”**，所以“当前位置**的**500米以内”提取不到500；
2. `ConversationNodes.parse_intent` 虽通过 `extract_implicit_location_range` 修正了 radius=500，
   但 `ConversationRegionResolver` 在 `is_user_location_prompt` 分支又无条件调用
   `parse_user_location_intent(prompt)` 覆盖成 radius=None，丢失了已修正半径；
   区域未解析使 AUTO_ESTIMATED 无法计算，于是同时出现缺失半径 + 缺失数量两张澄清。
3. 新加的“地址+1km+的药店”地址语法还会把“当前选定位置300米”误当地址，需要排除位置指代词。

修复：

- `_USER_LOCATION_RADIUS_PATTERNS` 允许“当前位置的500米/附近300米/1km以内”的“的/附近”；
- `parse_user_location_intent` 在主正则未取到半径时回退调用
  `extract_implicit_location_range`；
- region_stage 使用的 `parse_user_location_intent` 现在与 parse_intent 的隐式范围修正一致；
- 地址+半径语法排除 `当前/选定/我的/这里/半径/阈值/服务/覆盖` 等位置指代或参数词；
- 新增 5 个测试：完整用户句、带“的/内/1km/当前选定位置”变体，
  断言 `radius=500m`、面积约0.785 km²、服务阈值默认800、AUTO数量=1、
  `canConfirm=true`、`clarifications=[]`、回复不含“还需要补充/还需要分析范围半径”。
- 真实后端验证修复后：

```text
用户：分析当前位置的500米以内的药店分布
parseSource=LLM, canConfirm=true, needsClarification=false, taskCreated=null
region.name=花园锦绣公馆附近 500 米
region.radiusMeters=500.0, areaSquareMeters=785082.79
parameters: serviceThresholdMeters=800(APPLICATION_DEFAULT),
            newFacilityCount=1(AUTO_ESTIMATED)
clarifications=[]；不再要求补充半径或数量
```

#### P1 — 真实用户误读：“推荐新增 1 家（面积自动评估）”不是算法结论（已修复文案并核对实际任务）

用户看到确认卡“推荐新增：1 家，按区域面积自动评估”并质疑“不是根据算法推荐的吗”。

真实任务 `task_3e0a544afb7b4d2a` 查询结果：

```text
status = COMPLETED
输入预算：newFacilityCount=1 (AUTO_ESTIMATED)，来源：AREA_QUOTA_V1
实际算法：ROAD_MULTI_OBJECTIVE_CP_SAT / LEXICOGRAPHIC_MCLP_PMEDIAN_PCENTER_DISPERSION
analysisMode = WALKING_NETWORK
optimization.status = OPTIMAL, hasSolution = true
候选池 = 20 个，k = 1，实际选中 1 个：cand_014
selectedFacilityCount = 1, suggestedFacilityCount = 1
suggestedFacilityCountSource = WALKING_NETWORK_MARGINAL_BENEFIT
平均路网出行距离改善 61.45 m，最差改善 28.079 m
需求/面积覆盖率原本已 100%，objectiveValue=0，收益来自后续出行距离目标
```

根因：`AUTO_ESTIMATED` 只是确定性面积配额产生的**优化预算 k（输入）**：
`0.785 km² × 45% ÷ π×0.8² ≈ 0.18 → 向上取整为 1 家`，并不是 GIS/CP-SAT 的最终推荐。
旧文案把它叫“推荐新增”，与任务完成后的算法结果混淆。

修复：

- 用户进一步要求前端不要展示 AUTO 预算这句，最终实现为：**AUTO_ESTIMATED 的 newFacilityCount 及其面积配额依据完全不进入确认前回复和确认卡**；
  API 仍保留该参数作为 GIS/MCLP 的 k 输入，任务结果接口仍按算法输出建议/实际选中数量；
- 用户/LLM 明示数量时显示为“优化预算上限 N 家（最终以 GIS/MCLP 结果为准）”；
- 任务结果区域保留“建议新增/实际选中”的算法后终值（`WALKING_NETWORK_MARGINAL_BENEFIT`）；
- 澄清卡/澄清句把 newFacilityCount 描述为“优化预算/新增药店数量 k”，不再暗示预先推荐；
- 更新前端 E2E 断言：首轮确认卡不显示“初始优化预算/推荐新增/AUTO/非最终推荐”，
  也不渲染 confirm-param-newFacilityCount；用户显式改数量为2后才显示该行；
- 真实后端复验：回复不含“自动评估依据/初始优化预算/推荐新增药店”，但 API parameters 中仍有
  `newFacilityCount=1,AUTO_ESTIMATED`，确认后任务/算法选点照常工作。

---

## 二、新增的测试体系（可复用、多轮、真实生产链路）

### 2.1 新增目录与框架

```text
backend/tests/interaction/
  __init__.py
  scenario_runner.py                  # ConversationScenario：真实 chat → graph → session → task API
  test_draft_update_scenarios.py      # 17 用例：场景 D/E 参数、范围、GIS、Token、确认
  test_state_security_and_full_chain.py # 9 用例：Token 快照、并发/冲突、过期、慢 claim、全链路
  test_implicit_range_regressions.py  # 7 用例：用户实测“1km以内/我说的不是1km吗”回归
  test_map_location_typo_fallback.py   # 5 用例：行政区前缀错字的安全 Provider 重试/显式选择
  test_address_range_display_regressions.py # 4 用例：“地址+1km的药店”半径/门址展示与服务阈值分离
  test_implicit_range_regressions.py 增量 5 用例：当前位置的/附近半径变体与AUTO数量免重复澄清
  intent_corpus.py                    # 75 条带上下文语义语料 + 生产确定性分支预测器
  test_intent_matrix.py               # 意图准确率/高风险混淆/矩阵门禁
frontend/e2e/interaction-quality.mjs  # 32 checks 真实 UI+Pinia+后端全链路/并发/澄清卡/刷新
frontend/scripts/run-interaction-e2e.mjs # 隔离启动确定性后端/Vite，离线可重复，不杀用户 dev server
frontend/tests/agentInteraction.test.mjs # Node 24 纯单位测试（TS helper）
scripts/agent_interaction_gate.py     # 本地/CI 统一门禁入口
.github/workflows/agent-interaction-quality.yml # 唯一新增 CI workflow（仓库原无 CI）
docs/agent-interaction-intent-matrix.json # 意图评测机器可读结果
```

测试不依赖真实 DeepSeek/高德/网络：

- `tests/conftest.py` 默认 `agent_llm_enabled=false / agent_loop_enabled=false / MOCK`；
- `ConversationScenario` 使用真实 `AgentChatService`、Conversation Graph、`AgentSessionService`、`RegionService`、`TaskService`、参数治理；
- Provider 替换为确定性 fixture（行政区/POI/地理编码）；
- 新 E2E runner 独立启动 `AGENT_LLM_ENABLED=false AGENT_LOOP_ENABLED=false MOCK DATABASE_URL=memory:// OSM_ENABLED=false` 后端和独立 Vite，结束后只关闭自己子进程；不使用/不停止用户已有服务。

### 2.2 场景 A/B/C/F 覆盖归属

| 场景 | 覆盖文件/测试 | 关键断言 |
|---|---|---|
| A 地点定位与逐级消歧 | 既有 `tests/api/test_map_location_pending.py`（27）+ 本轮全链路 | 原始查询/父级保留、逐轮补充/修正/选择、多候选不覆盖位置、唯一/选择才 `map_fly_to`、无任务 |
| B 地点变更 | 既有参数化 `test_map_location.py`（多地点×多表达）+ 本轮 intent corpus | 定位到/当前位置改成/分析中心切换/地图移动/以后以…作为分析中心/查看…在哪里/将地图中心设到；清洗后查询为目的地 |
| C 当前位置/GPS | 既有 `test_selected_location_context.py`、`test_agent_user_location.py`、`e2e/selected-location.mjs`、`e2e/geolocation.mjs` | 有 MAP_POI 时“分析当前位置”不调用 GPS；只有显式真实位置才 GPS；失败不伪装成功 |
| D 分析参数修改 | 本轮 `test_draft_update_scenarios.py` 17 + E2E 32 checks | 2km 草稿→1km吧→新 regionId/Polygon/面积/半径、阈值不变；500m/3000m/显式范围；服务半径只改阈值不改 Polygon；数量 0/2/3；同时/连续修改；缺失值保护；取消；修改后确认 |
| E 草稿/Token 安全 | 本轮 `test_state_security_and_full_chain.py` + 既有 confirmations/phase8 + E2E | 旧 Token 失效、新 Token 绑定最新 region+fingerprint、跨上下文/参数篡改 CONFIRMATION_STALE、一次消费、并发最多一次、重复确认无第二任务、edit+confirm 冲突拒绝 |
| F 新请求/冲突 | 本轮 pending map 回归 + state tests + existing pending suite | pending 地点期间新分析/新定位/真实GPS/取消/过期；过期地图交互不再劫持新分析草稿的三家；旧请求不覆盖新草稿/确认 |

### 2.3 意图评估体系

`intent_corpus.py` 包含 **75 条**语义语料、10 类：

```text
地图定位 6 / 地点修改 6 / 地点补充 6 / 地点消歧 5 / 分析请求 9 /
参数修改 21 / 任务确认 5 / 任务取消 6 / GPS定位 5 / 无关新请求 6
```

每类包含短消息、省略表达、相似但意图不同表达、歧义/上下文依赖：

- 同一 `"0"/"三家"/"只分析现状"` 无 draft 时是分析请求，有 draft 时是参数修改；
- 同一 `"1"` 无 pending 时是其他/参数，有 pending map 时是地点消歧选择；
- 同一 `"重新定位到某地"` 是位置修改，不是 GPS；“重新定位我真实位置”才是 GPS；
- `"半年/半径"` 等关键词相似但上下文不同；
- 参数修改、任务确认、任务取消、无关请求之间设高风险混淆门禁（均为 0）。

评测使用生产确定性分支函数（`parse_map_location_command`、`requires_real_browser_gps`、`detect_draft_update`、`_is_confirm_text`、`_extract_pending_correction`、`PendingLocationFollowupOutput` 等），不调用真实 LLM；因此是**可重复的确定性门禁**，不把某个 prompt 的主观输出当作 ground truth。LLM 语义分类可另用可选在线脚本评估，不在本离线门禁中。

结果：

```text
75 / 75 正确 = 100.0%
高风险误分类 = 0
完整 10×10 混淆矩阵见 docs/agent-interaction-intent-matrix.json
```

高风险错误统计（本次语料全为0）：

| 风险 | 定义 | 次数 |
|---|---|---:|
| 错误创建分析任务 | 非分析被分类为分析/触发任务 | 0 |
| 错误确认旧草稿 | 参数修改/取消/无关被分类为确认 | 0 |
| 错误触发 GPS | 非 GPS 被分类为 GPS | 0 |
| 错误覆盖位置 | 非定位/修改被分类为地点变更 | 0 |
| 错误修改草稿 | 非参数修改被分类为参数修改 | 0 |

---

## 三、修复文件清单、前后对比与测试数量

### 3.1 新增文件

```text
backend/app/application/agent_draft_updates.py
backend/app/application/agent_draft_fingerprint.py
backend/tests/interaction/__init__.py
backend/tests/interaction/scenario_runner.py
backend/tests/interaction/test_draft_update_scenarios.py
backend/tests/interaction/test_state_security_and_full_chain.py
backend/tests/interaction/test_implicit_range_regressions.py
backend/tests/interaction/test_map_location_typo_fallback.py
backend/tests/interaction/test_address_range_display_regressions.py
backend/tests/interaction/intent_corpus.py
backend/tests/interaction/test_intent_matrix.py
frontend/src/utils/agentInteraction.ts
frontend/tests/agentInteraction.test.mjs
frontend/e2e/interaction-quality.mjs
frontend/scripts/run-interaction-e2e.mjs
scripts/agent_interaction_gate.py
.github/workflows/agent-interaction-quality.yml
docs/agent-interaction-quality-audit-report.md
docs/agent-interaction-intent-matrix.json
```

### 3.2 修改文件（生产）

| 文件 | 修复前 | 修复后 |
|---|---|---|
| `backend/app/application/agent_chat_service.py` | 短回复无上下文重解析；旧 draft 重复；confirm 上下文可覆盖；过期/慢 claim/位置重定位冲突 | `_prepare_turn` 检测 `draft_update`；跳过 LLM loop/gate 走确定性图；confirm snapshot fingerprint 校验；`DRAFT_CANCELLED`、`DRAFT_UPDATE_VALUE_REQUIRED`、`REGION_NOT_RESIZABLE` 预检；真实 GPS/新定位顺序修复；保留 draft `regionResolved` context；loop 上下文带 region radius/area/centroid |
| `backend/app/agent/conversation/nodes.py` | parse 只靠新 prompt；draft 无 region 快照 | `draft_update_intent` 生效时构造 `DRAFT_UPDATE` parsed intent（不调用无上下文 LLM）；draft 持久化 `regionResolved` 服务端快照 |
| `backend/app/agent/conversation/region_stage.py` | 半径变化不会触发重算；`regionIntent NONE` 只复用旧 region | `region.resize_buffer` Skill 调用：按既有 buffer 中心重建 Polygon/面积/radius，新 regionId，再进入正常参数治理（AUTO 数量依面积重算） |
| `backend/app/application/region_service.py` | 无 resize 方法 | 新增不可变 `resize_buffer_region(regionId,radius)`：继承中心/名称/来源，仅重算 UTM 缓冲区；旧 RegionRecord 不修改；不调用 geocoder/Provider |
| `backend/app/agent/skills/region_skills.py` | 4 个 region Skill | 注册白名单 `region.resize_buffer`（16 Skills）带 schema/权限/审计；不改 GIS 算法边界 |
| `backend/app/application/agent_session_service.py` | Token 只绑 region；无 draft cancel；旧 claim 被自己过期清理 | pendingConfirmation `draftFingerprint` 绑定；consume 校验指纹；legacy save_draft 清旧 Token；`cancel_draft()` 原子清 draft/token；慢 provider claim 保活 fence；任何失败不覆盖最后有效草稿 |
| `backend/app/application/agent_draft_fingerprint.py` | 无 | 规范化有效参数值/来源+regionId 的 SHA-256；数值 int/float 归一、默认参数排除 |
| `backend/app/application/agent_draft_updates.py` | 无 | 带上下文确定性 Grammar：裸半径/显式服务半径/数量/组合/连续/缺失值/取消；不处理初始请求；无地点硬编码 |
| `backend/app/application/agent_parameter_governance.py` | 只有 base invalid/AUTO 时才允许裸数量覆盖 | 任何 standalone bare count 都可覆盖之前显式/LLM count（完整初始句不匹配 anchored grammar） |
| `backend/app/application/map_location_service.py` | 位置变更/查看句式可能带引导词 | 通用清洗“以后以/查看/…作为分析中心”等前缀；支持“将地图中心设到/设置到”等动词 |
| `backend/app/agent/graph/nodes.py` | NO_UNMET_DEMAND 时 suggested count 仍为请求预算；报告声称无候选但实际 pool>0 | MCLP 无选中时业务建议校正为 0，source `RECONCILED_NO_SELECTED_FACILITY`，保留 requestedFacilityCount/k/selectionShortfall/候选池；有解时 selected ids/counts 三处一致 |
| `backend/app/application/report_builder.py` | “业务建议新增数量为 2 家，未生成候选点（候选点 4 个）” | “请求新增预算 N 家，业务建议新增数量为0家，候选点池 X 个，MCLP状态…实际选中0个（selectionShortfall=…）”；不把候选池说成未生成 |
| `backend/app/agent/conversation/state.py` | 新字段不在 State schema 会被 LangGraph 丢弃 | 增加 `draft_update_intent`、`context_region_intent` State 字段 |
| `frontend/src/stores/agent.ts` | 澄清卡只改本地；confirm 不挡 parsing；普通响应无 requestSequence；本地 setParameter 保留旧 token | 澄清卡异步 round-trip 到真实后端；确认/解析互斥；所有响应最新 requestSequence 才 apply；`DRAFT_CANCELLED` 清 draft/token/region；本地 setParameter 清 token；CONFIRMATION_* 错误清 token；card 同步 token/draftVersion |
| `frontend/src/components/chat/AgentClarificationCard.vue` | submit 同步本地 | async 调用真实后端；继续/只分析现状按钮都 round-trip |
| `frontend/src/components/chat/RegionConfirmCard.vue` | 不展示参数；无 readiness/data hooks | 实时展示参数值/来源、data-testid、draftVersion、regionId、canConfirm、tokenPresent；确认按钮由 canConfirm 冻结 |
| `frontend/src/components/analysis/CandidateList.vue` | 建议新增=请求预算导致矛盾 | 显示业务建议 0 / 请求预算 / 候选点池 / 实际选中；候选池仅诊断 |
| `frontend/src/api/agent.ts`、`frontend/package.json` | 上轮 pendingInteraction 类型；本轮无 interaction E2E script | 增加 `test:e2e:interaction` |
| 既有测试需更新的安全契约 | 旧 confirm-context override 测试期望旧 token 可用新参数 | 更新为 `CONFIRMATION_STALE`、匹配 context 才能确认；新增 region.resize_buffer white-list 16、planner skill count 16 |

### 3.3 新增测试数量 / 覆盖

```text
后端原有完整套件基线：537 passed, 1 skipped
本轮新增 interaction：49 tests（17 + 9 + 2 + 12 + 5 + 4）
最终完整：586 passed, 1 skipped

前端 Node 单元：原有29 + 新增2 = 31 passed
前端 E2E：
  acceptance               33/33
  geolocation              22/22
  map-focus                27/27
  selected-location        24/24
  pending-location         12/12（真实后端+真实AMap，上轮保留）
  interaction-quality      32/32（本轮新增，离线确定性，真实Vue/Pinia+真实后端服务）
合计 150/150 checks，pageErrors=[]
```

全链路 E2E 32 checks 实际验证：

1. 从 MAP_POI SelectedLocationContext 发起“分析当前位置2km内药店”；
2. 真实 Pinia 草稿 + regionStore Polygon + 确认卡 + Token；
3. 解析“3000米”延迟返回期间，旧确认卡冻结、startAnalysis 被拒绝、旧 token 未消费、无任务；
4. 释放延迟响应后草稿进入 3000m，随后 `1km吧` → 新 regionId、Polygon 几何变化、面积比例约 1/4、名称/中心/MAP_POI 不变、fitRequest 增加、Token 轮换、卡片实时显示 1000 米；
5. `数量2` → 仅 count 变化（2/LLM_PARSED）、regionId/面积不变、Token 轮换、无任务；卡片显示 2 家；
6. `服务半径改成1000米` → 阈值 1000、source=LLM_PARSED、Polygon/面积/regionId 不变、Token 再次轮换、draftVersion 与卡片一致；
7. 用旧 token 调真实后端确认 → `CONFIRMATION_*` 拒绝、不创建任务、新 token 仍 ready；
8. 点击「开始分析」→ 路由 `/tasks/task_...` → 后端任务 COMPLETED → 前端 taskStore 有 result/candidates，后端 task/result 参数正是 count=2/threshold=1000、region 正是最新1000m region；
9. 计数契约一致：requested=2、k=2、selected=0（NO_UNMET_DEMAND）、selectionShortfall=2、业务建议校正为0、候选池4只诊断；报告/前端文案不再矛盾；
10. 刷新 `/tasks/:id` → taskId/status/result/candidates 再次从后端恢复；
11. 第二标签页初始 `服务半径10米` → 澄清卡、无 token、确认按钮禁用；输入 800 点击澄清卡 → 真实后端 DRAFT_UPDATE + 新 token + canConfirm → 卡片消失、按钮可用 → 确认创建第二个任务 COMPLETED，后端参数=800；
12. 整个流程无 pageerror；隔离后端/前端子进程在退出时关闭。

---

## 四、回归门禁与 CI

### 本地统一门禁

```powershell
# 仓库根目录；包含 Agent 相关后端测试 + 前端 typecheck/lint/test/build + 确定性全链路 E2E
python scripts/agent_interaction_gate.py --with-e2e

# 更严格：再加完整后端 pytest
python scripts/agent_interaction_gate.py --with-e2e --full-backend

# 后端快速回归
python scripts/agent_interaction_gate.py --backend-only
```

门禁默认运行：

```text
backend Ruff
backend pytest：tests/interaction + Agent chat/parse/planner/confirmations/
  confirmation_security/selected_location/user_location/map_location/
  map_location_pending/persistence/stability/tests/agent 全部相关回归
frontend typecheck / lint / Node unit / build
可选：确定性全链路 Playwright E2E（自启动独立服务器，无外部 API）
```

### CI

仓库审计时**没有既有 CI 配置**；新增唯一的 `.github/workflows/agent-interaction-quality.yml`（未搭建第二套 CI 服务）。流程：

```text
checkout → setup-python 3.12 → setup-node 24 → pip install
→ npm ci → playwright-core install chromium
→ python scripts/agent_interaction_gate.py --with-e2e --full-backend
```

CI 不提供任何真实 DeepSeek/AMap Key，不执行在线 provider 测试；本地真实上游 E2E 脚本仍可选，不进入离线门禁。

---

## 五、验收数据（本轮最终执行）

```text
后端 Ruff (app/tests): All checks passed!
后端 Pytest (完整): 586 passed, 1 skipped（包含 49 个 interaction tests）
（修复前完整套件基线：537 passed, 1 skipped；新增 49 interaction tests）

前端 TypeScript: vue-tsc --noEmit -p tsconfig.app.json 通过
前端 ESLint: eslint src --max-warnings=0 通过
前端 npm test: 31 passed, 0 failed
前端 npm run build: 通过

Playwright：
  test:e2e                    33/33 checks, pageErrors=[]
  test:e2e:geo                22/22 checks, pageErrors=[]
  test:e2e:focus              27/27 checks, pageErrors=[]
  test:e2e:location           24/24 checks, pageErrors=[]
  test:e2e:pending            12/12 checks, pageErrors=[]
  test:e2e:interaction        32/32 checks, pageErrors=[]（新，离线确定性）
  ─────────────────────────────────────────────────────────────
  合计 150/150 checks 通过

> 用户“分析1km以内…”/地图错字 fallback/地址门址展示/“当前位置的500米”修复后的最终复跑：后端 586 passed, 1 skipped；
> interaction E2E 32/32 再次通过，geo/focus/location/pending 均通过。
> 真实上游 `test:e2e` acceptance 本次复跑时后端任务因 AMap 账号日配额
> `USER_ABROAD_DAILY_QUERY_OVER_LIMIT (infocode=10045)` 在 DATA_PROVIDER_ERROR 失败，
> 属于外部 Provider 配额，不是交互状态回归；上表 33/33 为配额耗尽前同一脚本的通过记录。
> 离线确定性门禁不依赖该上游 Provider。

意图评估（确定性语料）：
75/75 correct = 100.0%
  0 分类错误 / 0 高风险错误
  地图定位 6/6；地点修改 6/6；地点补充 6/6；地点消歧 5/5；
分析请求 9/9；参数修改 21/21；任务确认 5/5；任务取消 6/6；
  GPS定位 5/5；无关新请求 6/6
```

### 关键场景通过率

| 场景组 | 通过/总数 |
|---|---:|
| 多轮地点消歧 + 位置选择（既有+本轮） | 100% |
| 地点变更表达（参数化多地点/多表达） | 100% |
| 当前位置/GPS 优先级与失败不伪造 | 100% |
| 参数/范围修改、Polygon/面积/Token 更新 | 100% |
| 草稿/Token 安全、旧 Token、并发/重复确认 | 100% |
| 新旧请求冲突、过期/取消/慢 Provider | 100% |
| 前端真实 Store/地图/确认卡/任务结果/刷新（新 E2E） | 32/32 |
| 意图 10 类矩阵 | 75/75 |

---

## 六、未解决问题与明确边界

以下问题在本轮审计中**确认存在但未做完整架构改造**，不把它们伪装成已解决；已在本轮范围内能安全修复的确定性路径已修复并测试：

1. **地图绘制/地点搜索与 Agent parse/confirm 的完整并发协调（中风险）**
   - `regionStore.run()` 的 drawing 仍无 request sequence/Abort；`MapLocationSearch` 仍走 legacy `/agent/parse` 后直接 `regionStore.setCurrent`；
   - 本轮在 `AgentStore.syncCurrentRegion`/`parsePrompt`/`startAnalysis` 加了 parsing/starting 闸门、所有 parse/confirm response 的 requestSequence 守卫，阻止了“确认与新参数解析并行覆盖”及迟到 parse 覆盖；
   - 但“确认进行中另画一个区域并让地图/旧任务结果混排”的完整 epoch 协调、旧 layer/getTask 迟到响应清理、SSE stage 单调 reducer 仍未实现/未做全量 E2E；需要在现有 regionStore/taskStore 上继续引入统一 operation epoch，避免无关大规模重构。
2. **Workspace 刷新后的服务端草稿/Token 重建（中风险）**
   - `/tasks/:id` 刷新恢复已在本轮 E2E 验证；
   - `/workspace` 刷新目前仍保留 region/selectedLocation 但 AgentStore.draft/token 仍只在内存；没有新增“刷新恢复未确认草稿”功能（本轮目标不以增加新功能为主），保留为后续产品决策。
3. **LLM/ToolLoop 在线路径的语义质量**
   - 本轮离线门禁验证的是确定性路由、受限分类器契约、生产 Graph/服务/Token/GIS；未把真实 DeepSeek 在线回答纳入 CI；
   - 现有 map location/follow-up 受限 LLM 分支保留，但本报告不对其在线准确率作承诺；确定性矩阵是离线回归门禁，不是在线 LLM benchmark。
4. **多用户/会话所有权与认证边界**
   - 系统默认单用户本地 MVP；sessionId/userId 由调用方提供，未在本轮新增用户归属鉴权或跨用户隔离模型；该问题属部署安全边界，不是本轮参数/草稿状态修复范围。
5. **多轮对话的“取消修改=撤销上一编辑”**
   - 本轮采用清晰契约：`取消修改/取消当前分析/清空草稿` = 原子取消当前未确认草稿（含未确认修改）、清空 Token、保留会话 ID/地图选定位置但不创建任务；不是保留历史快照的 undo。
   - 如果产品要求“只撤销上一次编辑但保留更早草稿”，需要后续增加显式 draft revision 历史栈（当前优先避免再增加状态复杂度）。

---

## 七、结论

本轮把此前靠用户实际使用才能发现的基本交互问题转化为确定性的自动回归：

- 短参数/范围回复必须基于上一轮草稿上下文解析；
- 分析范围半径变化必须真正产生新 Polygon/面积，重新走 GIS Application Service，且只改该改的参数；
- 草稿确认 Token 绑定完整 region+参数快照，修改即轮换旧 Token 失效，修改与确认不能混在同一旧凭据回合；
- 澄清卡必须回后端验证并拿新 Token，不能本地假装可确认；
- 过期 pending 地图交互不能劫持新分析草稿；慢 Provider 的自身成功结果不能被自己过期 claim 清掉；
- 业务建议、请求预算、候选池、MCLP 选中数和报告/前端文案必须同一套计数语义；
- 无真实外部 API 的 49 个后端 interaction 测试、31 个前端单元、32 checks 的全链路 E2E 和 75 条意图语料共同组成可重复门禁，并接入唯一新增 CI workflow。
