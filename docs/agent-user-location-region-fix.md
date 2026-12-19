# 修复：“我当前位置 1km 的药店”在新乡却圈到深圳

## 问题原因

- 原 Agent 只支持 ADMINISTRATIVE / ADDRESS_BUFFER / DRAWING_REFERENCE / NONE 四种区域意图；
  “当前位置 / 我的位置”不在表达列表里，也不属于地址解析。
- 当同一浏览器会话里已有旧草稿区域（例如此前演示/测试留下的“深圳市南山区”），
  解析结果落到 `NONE`（或 `DRAWING_REFERENCE`）时会沿用旧草稿/当前区域 → 用户说“当前位置”却被圈到深圳。
- 虽然前端地图已用浏览器定位居中并显示“我的位置”蓝点，但这个当前位置从未上送给后端 Agent，
  所以“当前位置1km”无法作为分析区域；地图的视觉定位和 Agent 的区域解析是两套数据。

## 修复内容

### 1. 新增明确意图 `USER_LOCATION`

- `app/agent/schemas.py::RegionIntent.type` 增加 `USER_LOCATION`，并更新 LLM 解析提示；
- `app/agent/region_parser.py`：
  - 识别“当前位置 / 我的位置 / 我现在的位置 / 我所在的位置 / 我附近 / 离我最近 / 离我500米…”等短语；
  - 从文本中提取范围半径：“我当前位置1km” → radiusMeters=1000；支持 公里/千米/km/米/m；
  - 规则解析优先返回 `USER_LOCATION`，而不是会被当作 `DRAWING_REFERENCE` 或 `NONE`。
- `app/agent/llm.py` 更新 LLM prompt：说明 `我的位置/当前位置` → USER_LOCATION，不能当 DRAWING_REFERENCE 或旧区域；范围数字填 `regionIntent.radiusMeters`，不要当服务半径。
- 关键兜底：在 `resolve_region_intent` 中对用户原文再次检测当前定位短语，**强制覆盖 LLM 的 NONE/DRAWING_REFERENCE 结果**；因此即使 LLM 误判，也不会复用旧会话区域。
- `agent/tool_loop.py` 系统提示：用户说当前位置时不要调用行政区/地址工具，直接调用 `analysis_run_workflow`（不传 region_id），由工作流使用 `userLocation`；若定位缺失要如实提示授权定位，不得猜测城市。

### 2. 前端上送浏览器当前位置（WGS84）

- 新增 `frontend/src/stores/geolocation.ts`：共享浏览器当前位置 `{longitude, latitude, accuracy}`；地图定位成功后写入。
- `AMapMapCanvas.vue`：浏览器 Geolocation 与高德插件两个来源按 accuracy 择优后，把对应 WGS84 坐标写入共享 store；
- `VectorMapCanvas.vue`：同样写入共享 store；
- `AgentChatPayload` 新增 `userLocation?: {longitude, latitude, accuracy}`；
- `agent.ts::parsePrompt`：如果用户输入含“当前位置/我的位置/我附近/离我最近…”等，且 store 尚无位置，会先请求一次浏览器定位（`ensurePosition`），然后在 `/agent/chat/stream` 请求中带上 `userLocation`；确认请求也带上当前已知位置。
- `RegionConfirmCard.vue`：来源显示“浏览器定位（源 WGS84）”而不是误显示“高德地图”。

### 3. 后端接收并生成当前位置缓冲区

- `schemas/agent.py` 新增 `AgentUserLocation {longitude, latitude, accuracy}`；`AgentChatRequest` 新增可选 alias `userLocation`。
- `agent_chat_service._prepare_turn` 把 `userLocation` 放进 `initial_state.user_location`（只本轮使用，不写进旧草稿）。
- `RegionService.create_user_location_buffer(longitude, latitude, radius_meters, accuracy_meters)`：
  - 校验经纬度/半径（0–50000m）；
  - 在适用 UTM 米制投影下 `Point.buffer(radius)` → WGS84 Polygon，area≈πr²；
  - RegionRecord: `regionType=ADDRESS_BUFFER`、`source=USER_LOCATION`、`sourceProvider=USER_LOCATION`、`sourceCoordinateSystem=WGS84`、`name="我的位置附近 1000 米"`、warnings 说明浏览器定位精度与欧氏圆限制。
- 新白名单 Skill：`region.resolve_user_location`（registry 14→**15** 个 Skill），输入经 schema 校验，审计 `skillCalls` 可见。
- `conversation/nodes.py`：
  - 识别 `USER_LOCATION`：有 `user_location` → 调 `region.resolve_user_location`；
  - 无定位 → 显式 `LOCATION_REQUIRED` 错误（提示允许浏览器定位或直接说地点），**绝不回退旧草稿/默认深圳**；
  - 无半径 → `REGION_RADIUS_REQUIRED`；半径非法 → `REGION_RADIUS_INVALID`；
  - `_region_reply` 对 USER_LOCATION 返回“已根据你的当前位置解析分析区域：我的位置附近 1000 米…”。
- 旧会话兼容：即使同 session 之前存着深圳草稿，`USER_LOCATION` 分支不会走 `NONE + base_region_id` 复用。

## 验证

- 新增 `tests/api/test_agent_user_location.py`（3 项）：
  1. 规则解析 `我当前位置1km的药店` → USER_LOCATION / 1000m；`离我500米内的药店` → 500m；`当前区域/刚才画的区域` 仍为 DRAWING_REFERENCE；
  2. `/agent/chat` 带 `userLocation` (113.926,35.303) → region centroid(113.926,35.303)、radius=1000、sourceProvider=USER_LOCATION、ADDRESS_BUFFER、area≈π×1000²、skillCalls 包含 `region.resolve_user_location`；
  3. 先建立深圳旧草稿，再发“当前位置1km”但不带 userLocation → `LOCATION_REQUIRED` 且 `regionResolved=None`（不误用深圳）；带新乡 userLocation 重试 → 解析到 (113.926,35.303)，与旧深圳纬度差 >5°。
- 相关测试更新：Skill 总数 14→15（`test_analysis_skills.py`、`test_agent_chat.py`、`test_agent_chat_planner.py`）。
- 后端全量：**311 passed, 1 skipped, 2092 warnings（24.57 s）**，Ruff 通过。
- 前端：typecheck / lint / Node tests 10 项 / build 通过（JS **1,439.50 kB / gzip 491.01 kB**；CSS 60.16 kB / gzip 11.15 kB）。
- Playwright + 真实后端/真实 DeepSeek tool loop + 模拟新乡定位 `(lat 35.303, lng 113.926, accuracy 25)`：
  - 输入“帮我分析一下我当前位置1km的药店”；
  - 自动创建任务 `task_f95de0fc30fe4bcf`；
  - 结果 region：`name=我的位置附近 1000 米`, `regionType=ADDRESS_BUFFER`, `sourceProvider=USER_LOCATION`, `centroid=[113.926,35.303]`, `radiusMeters=1000`，地图圈在新乡市（市政府附近，约 3.14 km²），不再是深圳；
  - 截图 `docs/screenshots/00-location-analysis-result.png`；console 无错误。
  - 注：该 Playwright 验证为让任务快速完成通过请求拦截强制 `dataMode=MOCK`；位置/区域解析与真实 DeepSeek tool loop 均实际走通。真实用户默认仍为 REAL 数据。

## 剩余说明

- 如果用户没有授权浏览器定位或定位尚未返回：会明确提示需要允许定位或直接告知地点，不会猜深圳。
- 若用户在同一句既说“当前位置”又给了明确服务半径（如“服务半径 1km”），LLM 可同时填 `serviceThresholdMeters=1000`；只说“当前位置1km的药店”时按既有口径把 1km 作为**分析范围半径**，服务半径仍默认 800m（可在回答里补充“服务半径 1 公里”来覆盖）。
- 历史 `/agent/parse` 旧接口未接 userLocation（前端主流程使用 `/agent/chat/stream`）；如需可后续补齐。
