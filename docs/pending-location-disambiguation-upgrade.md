# CityDomain Brain V3.1 — Agent 多轮地点消歧与上下文连续性升级报告

## 1. 真实根因（来自代码 + SQLite 真实会话证据）

### 1.1 真实受影响会话

SQLite `agent_sessions` 中真实会话 `session_mxwka9t7_yoonfgo`：

```text
lastMessage = 百泉镇张雷村
turnCount = 1
chatHistory = []
pendingConfirmation = null
draft.parameters = {}
draft.regionIntent.type = NONE
turnAuditLog[0].parseSource = LLM
turnAuditLog[0].needsRegion = true
```

这说明第二轮“百泉镇张雷村”被当作**没有任何待处理上下文的普通一轮**：
LLM 解析出 `regionIntent=NONE`，只生成一个空草稿/等待区域，没有使用第一轮歧义定位上下文。

### 1.2 第一轮到底丢失在哪

真实调用链（修复前）：

```text
POST /api/v1/agent/chat(/stream)
  AgentChatService.chat / chat_stream
    _prepare_turn(req)                 # 读取 session draft / pendingConfirmation / chatHistory
    parse_map_location_command(prompt) # 命中 MAP_LOCATION
    _map_location_response(...)
      MapLocationService.locate(...)
      AMap Place Search -> 多个候选
      返回 map_choice_required uiEvent + “请选择更具体的地点” reply
    **直接 return，没有进入 _finalize_turn / save_session**
```

所以：

1. 候选列表只存在本轮 HTTP 响应的 `uiEvents[].data.candidates` 和回复文本里，
   **没有写入 AgentSession**；
2. `AgentSessionService` 只有 `draft` / `pendingConfirmation`（分析任务确认凭据），
   **没有 pending map location 状态字段**；
3. 第二轮进入 `_prepare_turn` 时只能读到上一轮会话（真实情况为空或只有其他分析草稿），
   无法知道第一轮正在等待地点补充；
4. MAP_LOCATION **绕过了正常 Conversation Graph**，没有 `_finalize_turn`，也不依赖
   LangGraph State 延续；每轮 State 重新初始化并非直接原因，真正原因是服务端没有
   **跨轮持久化的待处理交互状态**；
5. 第一轮也未写入 `chatHistory`，而且 `chatHistory` 只保留最近 12 条、仅用于闲聊/LLM
   对话理解，不做区域或地点真相；即使保留历史也不能作为可信定位上下文；
6. 第二轮“百泉镇张雷村”不是定位动作命令（无“定位到/地图/…位置”等动作），
   确定性 MAP_LOCATION parser 返回 None，fallback 线索也未命中，最终落入普通对话图；
7. sessionId 本身在前后端是正确贯穿的（前端 `cdb_agent_session_v1` + 请求 `sessionId`），
   但没有“会话绑定的待处理状态”可消费；不是 sessionId/threadId 丢失导致。

总结：**第一轮候选选择状态未持久化；MAP_LOCATION 没有通用 PendingInteraction；
第二轮缺少“补充/修正/取消/新请求”的关系判断和继承查询构造。**

## 2. 新的通用 PendingInteraction 设计

### 2.1 存储位置和结构

复用现有 AgentSessionStore / `agent_sessions` SQLite 表，不新增数据库/缓存：

```json
session["pendingInteractions"] = {
  "pi_xxxxxxxxxxxxxxxx": {
    "interactionId": "pi_...",
    "interactionType": "MAP_LOCATION_DISAMBIGUATION",
    "sessionId": "session_...",
    "originalQuery": "用户第一轮原始定位词",
    "normalizedQuery": "去空格/标点小写规范",
    "parentLocation": {
      "province": "...", "city": "...", "district": "...",
      "displayName": "已确认行政区组合"
    },
    "targetLocation": "下一轮完整搜索词",
    "localParts": ["用户原话中的局部地点片段"],
    "supplements": ["用户逐轮补充的原话片段"],
    "candidateResults": [
      {
        "locationName": "...", "formattedAddress": "...",
        "province": "...", "city": "...", "district": "...",
        "longitude": "...", "latitude": "...", "zoom": 16,
        "provider": "AMAP", "dataSource": "AMAP_POI_TEXT",
        "coordinateSystem": "WGS84", "placeId": "...", "accuracy": null
      }
    ],
    "status": "PENDING",
    "createdAt": "...Z", "createdAtEpoch": 0.0,
    "updatedAt": "...Z", "expiresAt": "...Z", "expiresAtEpoch": 0.0,
    "claimId": null, "claimExpiresAtEpoch": null,
    "attempts": 1, "version": 1,
    "lastError": null, "lastRelation": "SUPPLEMENT",
    "resolvedCandidate": null, "resolvedAt": null,
    "cancelledReason": null, "cancelledAt": null, "expiredAt": null
  }
}
```

- 状态生命周期：`PENDING → RESOLVED | CANCELLED | EXPIRED`；
- 只有 `pendingInteractions[id].sessionId == 当前 sessionId` 的记录能被当前会话消费；
- `pendingConfirmation`（分析确认 token）**保持独立**，不混用；
- 其它未来交互可复用同一 `interactionType` 字典键；当前实现
  `MAP_LOCATION_DISAMBIGUATION`；
- TTL：`agent_map_pending_ttl_seconds` 默认 600s；查询占位租约
  `agent_map_pending_claim_ttl_seconds` 默认 30s；
- `candidateResults` 仅来自服务器调用 AMap Provider 后的真实结果；
  记录它们不是为了把候选坐标当作用户确认位置，只有用户明确选择（序号/名称）
  或 Provider 唯一确定结果时才执行 MAP_FLY_TO。

### 2.2 原子生命周期（复用 SQLite 事务 / InMemory RLock）

`AgentSessionService` 通过既有 `session_store.mutate_agent_session(session_id, mutator)`:

- InMemory：`RLock` 内读-改-写；
- SQLite：`SqliteStore._write()` 使用 `BEGIN IMMEDIATE` 事务。

实现的方法：

```text
get_active_map_pending()            读取有效 PENDING，事务内标记过期 EXPIRED
get_latest_map_pending()            读取最近地图交互（用于过期提示/审计）
create_map_pending()                原子取消旧 PENDING 地图请求 + 创建新 PENDING
claim_map_pending()                 原子 claim：PENDING→带 claimId/claimExpiresAt 的 PENDING
update_map_pending_from_search()    claim 持有者用 Provider 结果更新候选/父级/目标并清 claim
resolve_map_pending()               claim 持有者唯一成功后 RESOLVED + 清理 claim
release_map_pending_claim()         搜索失败/异常：释放 claim，保留原 PENDING 内容和候选
cancel_map_pending()                CANCELLED（用户取消/新请求/真实GPS/新定位）
```

并发保护：

- 同一 PENDING 同时只允许一个有效 claim；第二个同会话补充消息得到
  `MAP_LOCATION_PENDING_BUSY` 控制响应，不调用 Provider、不修改 selectedLocation；
- claim 过期可安全接管；claim 被取消/新请求替换后，旧搜索结果无法 RESOLVED
  （`MAP_LOCATION_PENDING_SUPERSEDED`），不会用迟到的旧结果覆盖新请求；
- 搜索失败或 Provider 异常：释放 claim，保留原 pending、原 target、原候选，
  设置 `lastError`，允许用户继续补充/重试；
- 用户明确取消/新分析/新定位/真实 GPS：允许覆盖旧 claim 并将旧交互 CANCELLED，
  旧结果失去 claim 不再生效；
- `AgentSessionService.save_session` 现在显式保留 `pendingInteractions`，避免普通
  Conversation Graph 的 finalize 清除待处理状态。

## 3. 上下文判断、补充、修正、取消、新请求和 GPS

### 3.1 通用流程（`AgentChatService`）

```text
_prepare_turn()
  读取 active pending_map_interaction / expired map pending
chat / chat_stream
  _resolve_pending_map_turn(prepared)
    1. 若消息明确是待处理候选的序号/名称 → 原子 claim → 直接使用服务器 pending 中的候选
    2. 判断与上一轮 pending 的关系：
       CANCEL / NEW_ANALYSIS / NEW_MAP_LOCATION / BROWSER_GPS /
       CORRECTION / SUPPLEMENT / OTHER
    3. CANCEL → 原子 CANCELLED，不修改 selectedLocation，不调 Provider
    4. NEW_ANALYSIS / NEW_MAP_LOCATION / BROWSER_GPS
       → 原子取消旧 pending（原因 SUPERSEDED_BY_*），返回 None 放行给本轮正常流程
    5. OTHER → 不消费 pending，放行正常对话流程
    6. SUPPLEMENT/CORRECTION
       → 原子 claim
       → merge_local_parts + build_target_location 构造下一轮搜索词
       → _map_location_response -> MapLocationService -> AMap Provider
       → 唯一结果：resolve_map_pending → map_fly_to
       → 多候选：update_map_pending_from_search → map_choice_required，保持 PENDING
       → 无结果/异常：release claim，保留原 pending/selectedLocation
```

### 3.2 关系判断（确定性 + 受限 LLM 两层）

确定性（不依赖 LLM）：

- 取消命令：只接受整句“取消/算了/不用了/停止定位”等通用取消语义；
- 真实 GPS：复用 `requires_real_browser_gps()` 与 `parse_map_location_command()`
  (`user_current=True`)；
- 新 MAP_LOCATION：现有确定性规则命中明确的定位/位置变更命令 → 不复用旧上下文；
- 新分析：分析/覆盖/选址/推荐/半径/距离/任务等明确分析动作，或数字距离/附近设施
  分析语义 → 取消旧 pending，进入正常分析解析；
- 修正：`不是 A，是 B`、`说错了，应该是 B`、`不是 A，而是 B`、`我要的是 B` 等
  通用修正句式，提取的 B 必须是本轮原话中的连续片段；
- 默认短地点补充：若没有可用 LLM 或 LLM 不可用，则短的非问题、非闲聊、非分析回复
  被当作对上一轮“请补充更具体地点”的自然回答。

受限 LLM（扩展已有 `MapLocationIntentClassifier`）：

新增 `classify_followup(message, pending_context)`，只输出固定关系枚举：

```text
SUPPLEMENT | CORRECTION | CANCEL | NEW_MAP_LOCATION |
NEW_ANALYSIS | BROWSER_GPS | OTHER
```

并返回 `locationQuery`。验证规则：

- 只有 SUPPLEMENT/CORRECTION 填写地点片段；
- `locationQuery` 必须是当前用户原消息中逐字出现的连续片段；
- 不得生成/补全坐标、地址、父级行政区；
- 只在 pending 有效时调用，输入只有最小 pending 上下文和本轮原话，
  不传完整无限聊天历史；
- 分类器不可用/失败时回退到上述保守确定性路径。

### 3.3 父级行政区继承与目标查询构造

`pending_location.py` 仅做确定性字符串/上下文规则，不调用 LLM/Provider：

1. `derive_parent_location`：从 Provider 真实候选的 `province/city/district`
   取“所有候选一致”的行政区；存在冲突不猜测；已有父级在无新一致值时保留；
2. 初始 pending：`originalQuery` 来自第一轮地点词；`localParts` 去掉纯行政区
   和“某县的”中的行政区+所有格，保留用户原话局部地点（如“某镇”）；
3. 后续补充：合并已有局部片段和本轮原话片段：
   - 新片段包含旧局部（“某镇”→“某镇某村”）→ 替换为更具体原话；
   - 新片段是旧局部的进一步细化 → 追加；
   - 用户修正时，不否决父级局部片段；被否定且出现在本轮原话的旧局部才移除
     （不是某镇，是某村 → 移除旧镇，保留更上级行政区）；
4. `build_target_location`：拼接一致的省/市/县区 + 用户原话局部片段；
   若用户原话本身以某级行政区开头则不重复/不切断原话连续性；
5. 示例（仅测试数据，生产无这些名称分支）：
   - “某县的某镇” → parent=`某省某市某县`、local=`某镇`、target=`某省某市某县某镇`；
   - 下一轮“某镇某村” → target=`某省某市某县某镇某村`；
   - 下一轮“某个村” → 继承父级和某镇，target=`某省某市某县某镇某个村`。

### 3.4 优先级

1. 本轮用户明确新地点（确定性 MAP_LOCATION / `NEW_MAP_LOCATION`）→ 取消旧 pending，
   不以历史上下文覆盖新地点；
2. 当前会话有效 PENDING 地图消歧 → 补充/修正；
3. 已选定 SelectedLocationContext（由既有位置上下文机制管理）；
4. 明确真实 GPS → 取消旧 pending，使用现有浏览器定位路径；
5. 无法判断 → 不消费 pending / 正常对话或引导。

`pendingInteractions` 只帮助理解当前消息，**不自动修改** region、selectedLocation 或任务状态。

## 4. SelectedLocationContext / 地图状态同步

只有后端返回 `map_fly_to`（Provider 唯一明确结果，或用户明确选择服务器 pending 候选）
时，前端 `AgentStore.parsePrompt` 才：

1. `mapStore.flyToLocation(...)` 更新 `mapStore.focusLocation`，触发飞行；
2. `geolocationStore.updateSelectedFromMapData(...)` 更新 `selectedLocation`
   （source=`MAP_POI`、真实 POI 名称、WGS84 坐标、真实 placeId、provider/time）；
3. 地图状态栏/位置显示同步。

`map_choice_required`、取消、过期、busy、搜索失败均没有 `map_fly_to`：

- `geolocationStore.position` 不变（仍是真实浏览器 GPS）；
- `selectedLocation` 不变；
- `mapStore.focusLocation` 不变；
- `regionStore.current` / `taskStore.result` 不变；
- 不创建任务。

前端只新增 `AgentChatResponse.pendingInteraction` 可选展示摘要类型，
**不回传/不信任前端候选列表**；后端仍然以 session 中服务器保存的
`pendingInteractions` 和 AMap Provider 为准。

## 5. 修改文件与关键位置

新增：

```text
backend/app/application/pending_location.py
backend/tests/api/test_map_location_pending.py
frontend/e2e/pending-location.mjs
docs/pending-location-disambiguation-upgrade.md
```

修改：

```text
backend/app/application/agent_session_service.py
  PendingMapClaim + get_active/get_latest/create/claim/update/resolve/release/cancel；
  save_session 保留 pendingInteractions。
backend/app/application/agent_chat_service.py
  _pending_followup_relation / _match_pending_candidate /
  _resolve_pending_map_turn / _pending_control_response /
  _selected_map_response / _map_location_response pending lifecycle；
  chat + chat_stream 均接入。
backend/app/application/agent_dto.py
  AgentChatResponse.pendingInteraction 可选摘要。
backend/app/application/map_location_service.py
  MapLocationCandidate.province + ui_dump province；
  通用地图引导标点/礼貌语处理（“地图，给我定位到…”）。
backend/app/domain/map_location.py
  PlaceCandidate.province + MapLocationFollowupDecision。
backend/app/agent/map_location_intent.py
  PendingLocationFollowupOutput / classify_followup / validate_followup_output；
  MAP_LOCATION prompt version 1.1.0。
backend/app/providers/amap/client.py
  保存 AMap pname 到 province。
backend/app/core/config.py
  agent_map_pending_ttl_seconds / agent_map_pending_claim_ttl_seconds。
frontend/src/api/agent.ts
  pendingInteraction 类型（可选）。
frontend/package.json
  test:e2e:pending。
```

无数据库 Schema 变化：复用 `agent_sessions.payload` JSON 列，
通过既有 `mutate_agent_session` 的 SQLite `BEGIN IMMEDIATE`/内存锁保证原子性。

## 6. 自动化测试清单

新增 `backend/tests/api/test_map_location_pending.py`（27 个参数化/组合用例）覆盖：

1. 第一轮多候选 → 服务器持久化 PENDING、绑定 sessionId、候选/父级/目标/TTL/事件；
2. 第二轮只补充村名（4种完整程度：村名/镇村/县镇村/省市区镇村）→ 继承父级、唯一结果 →
   map_fly_to、WGS84/placeId、pending RESOLVED、无任务；
3. 只补充行政区名称 → 继承城市；逐轮补充 市→县→镇→村 连续四轮；
4. 修正原地点（保留未被否定的上级镇；否定旧镇时移除旧镇上下文）；
5. 候选序号/名称明确选择（1、第一个、选择第1个、完整候选名、定位到候选名）→
   用服务器 pending 候选，不二次调用 Provider；
6. 取消 pending（“算了，取消”）→ CANCELLED、无搜索/无 map_fly/无任务；取消后村名不复活；
7. 新分析请求 → 旧 pending CANCELLED(SUPERSEDED_BY_NEW_ANALYSIS)、正常解析区域、
   不把旧地点补充当分析位置；
8. 明确真实 GPS → 旧 pending CANCELLED(SUPERSEDED_BY_BROWSER_GPS)、
   map_fly_to source=BROWSER_GPS，不使用旧 POI；
9. 明确新 MAP_LOCATION → 旧 pending CANCELLED、不继承旧上下文；
10. 过期状态 → EXPIRED、继续补充不调用 Provider、不更新位置、引导重新发起；
11. 两个 session 隔离、各自 pending 不互相消费；
12. 同一 session 并发补充 → 只一个 claim/一次 Provider 调用，另一个返回 BUSY，
    成功后仅一个 RESOLVED；
13. 搜索 NOT_FOUND / Provider 异常 → 保留原 pending/target/候选、清 claim、lastError；
    后续重试成功；
14. 搜索多候选 → pending 更新、无 map_fly、不提前更新位置；继续细化后才 RESOLVED；
15. 修正/分类器 verbatim 校验；
16. 无关闲聊不消费 pending，普通 save_session 后 pending 保留；
17. SQLite 两个独立实例共享 pending，原子 claim 只允许一个实例；
18. 所有补充/选择/取消/GPS 回合 taskCreated=null、无任务创建。

既有回归测试全部保留：

- `test_map_location.py`（MAP_LOCATION 识别/候选/地图事件）；
- `test_agent_user_location.py`、`test_selected_location_context.py`（GPS、位置上下文、
  confirmationToken 位置绑定）；
- 地图焦点/刷新/selectedLocation E2E。

## 7. 测试结果（最终）

```text
后端 Ruff: All checks passed!
后端 Pytest: 537 passed, 1 skipped, 2532 warnings in 22.36s

前端 npm run typecheck: 通过
前端 npm run lint: 通过
前端 npm test: 29 passed
前端 npm run build: 通过

E2E:
  test:e2e            33 checks / 33 passed（acceptance，含 WALKING_NETWORK/降级分支）
  test:e2e:geo        22 checks / 22 passed（GPS）
  test:e2e:focus      27 checks / 27 passed（地图焦点）
  test:e2e:location   24 checks / 24 passed（SelectedLocationContext）
  test:e2e:pending    （真实后端+真实AMap多轮地点消歧）12 checks / 12 passed, pageErrors=[]
```

## 8. 真实 AMap 多轮验证

真实后端、真实 AMap Place Search、真实 session（`pending_real_probe2_...`）：

第一轮：

```text
用户：地图，给我定位到辉县的百泉镇
parseSource=MAP_LOCATION, supported=true, taskCreated=null
uiEvents: map_choice_required（5 个候选）
pending:
  interactionType=MAP_LOCATION_DISAMBIGUATION
  status=PENDING
  originalQuery=辉县的百泉镇
  parentLocation=河南省/新乡市/辉县市
  targetLocation=河南省新乡市辉县市百泉镇
```

第二轮：

```text
用户：百泉镇张雷村
parseSource=MAP_LOCATION, supported=true, taskCreated=null
uiEvents: map_choice_required（真实 AMap 仍返回多个候选）
pending:
  interactionId 与第一轮相同
  status=PENDING（未自动更新 SelectedLocation）
  parentLocation=河南省/新乡市/辉县市
  targetLocation=河南省新乡市辉县市百泉镇张雷村
```

第三轮（用户明确从服务器 pending 候选中选择序号）：

```text
用户：1
parseSource=MAP_LOCATION, supported=true, taskCreated=null
uiEvents: map_fly_to
  locationName=辉县市百泉学校
  locationSource=MAP_POI, provider=AMAP
  placeId 来自 AMap（真实 Provider ID）
  longitude/latitude = Provider GCJ02 经现有服务转换后的 WGS84
pending.status=RESOLVED；resolvedCandidate=同一次 map_fly_to 候选
```

真实浏览器 E2E `test:e2e:pending`（真实后端 + 真实 AMap 搜索，前端确定性 Vector 地图）：

```text
12 checks / 12 passed, pageErrors=[]

初始：selectedLocation=我的真实位置/浏览器定位，geolocation 调用1次
第一轮歧义：不更新 selectedLocation/focus，不创建任务，无新 GPS 调用
第二轮补充：仍歧义时保持旧 selectedLocation/focus，pending仍PENDING
用户选1：map_fly_to -> selectedLocation=该POI/位置来源地图地点，
         .focus-location-marker=1，与 map_fly_to 一致，
         geolocation调用仍为1，无任务创建
```

## 9. 边界/说明

- Pending TTL 默认10分钟，可通过配置调整；过期后必须重新发起定位；
- LLM 仅做关系/实体语义判断，地点与坐标必须经过现有 AMap Place Search；
  分类器不可用时保守确定性规则仍能完成取消、新请求识别、常见修正和短地点补充；
- `pendingInteractions` 不是任务创建授权，不替代 `confirmationToken`；
- 等待补充地点不是已确认位置：只有明确候选选择或 Provider 唯一结果产生 `map_fly_to`；
- 生产代码不含任何测试地点/测试对话分支；所有地点名仅存在测试数据/参数化夹具。
