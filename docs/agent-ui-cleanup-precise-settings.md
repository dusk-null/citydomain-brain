# UI 精简（用户验收）：删除精准设置与审计/状态展示，等待只转圈，地图右键取消选中

> 用户要求：删掉“本轮审计 · LLM_CHAT · deepseek-chat … tokens”一排；等待 AI 回复只显示转圈；删掉“自己填写详细地点”的精准设置前后端；删掉页头“示范场景 / 药店 PHARMACY”“MVP · 单 Worker · 内存存储”“后端在线”；地图只保留浏览/矩形/多边形，圈中后右键可取消选中。

## 前端

- `frontend/src/components/chat/ChatPanel.vue`
  - 删除整个 `turn-audit` 行（本轮审计 / parseSource / model / elapsedMs / tokens / 上限）；`agent.lastTurnAudit` 数据仍存在 store（审计 API 未删），只是不再展示。
  - 等待态 `typing-bubble` 只保留 `spinner`，不再显示 `streamStage` 文案和“（未确认前不会创建任务）”。
- `frontend/src/components/chat/ContextStatusBar.vue`
  - 上下文 chip 从 `<button>` 改为不可点击 `<span>`；删除“点击打开精确设置/点击微调”的 title 与解析中提示行；区域/半径/数量/模式仍只读回显。
- `frontend/src/App.vue`
  - 删除 header-meta：`示范场景 · 药店 PHARMACY`、`MVP · 单 Worker · 内存存储`、`后端在线/离线/检测中`；删除页面 mount 时的 `/health` 轮询与相关样式。页头仅保留品牌/副标题。
- 删除精准设置前端：
  - 删除 `frontend/src/components/chat/PreciseSettingsDrawer.vue`、`RegionSelector.vue`；
  - `WorkspaceView.vue` 移除抽屉引用；`RegionConfirmCard.vue` 删除“修改参数 / 重新选区域”按钮；`ChatComposer.vue` 更新提示文案；
  - `stores/agent.ts` 移除 `SettingsFocus`、`settingsOpen/settingsFocus/settingsRequest`、`openSettings/toggleSettings/closeSettings` 及导出；参数修改只通过对话/澄清卡（`setParameter`/`answerClarifications` 保留）。
  - `stores/region.ts`、`api/regions.ts` 移除 `resolveAdministrative/resolveAddressBuffer` 与 `createAdministrative/createAddressBuffer/geocode`，仅保留 `createDrawing`。
- 地图交互（`AMapMapCanvas.vue`、`VectorMapCanvas.vue`）
  - 工具栏保留 **浏览 / 矩形 / 多边形**；空状态提示改为“对话或矩形/多边形圈选；圈中后右键地图可取消选中”。
  - 根节点 `@contextmenu.prevent="onMapContextMenu"`：
    - 绘制进行中右键 → `cancelDrawing()`（与 Esc 一致）；
    - 浏览态且已有选中区域（regionStore.current 或 agent draft.regionResolved）→ `regionStore.clear()` + `agentStore.clearRegionSelection()` + 清候选选中 + tooltip；确认卡消失、地图 region 图层消失、上下文回到“区域：未选择”；
    - `agentStore.clearRegionSelection()` 清空当前草稿/最新任务卡并 bump draftVersion（不动历史消息/sessionId）；解析/创建中忽略右键。
- E2E 脚本适配：
  - `frontend/scripts/e2e-mock.mjs`：初始断言页头/审计/抽屉不存在；解析区域后增加**右键地图取消选中**断言（确认卡卸载、ctx-region 未选择、图层无 region），再重新解析；修改半径改为对话输入“把服务半径改成 1000 米”（来源断言由 USER_EXPLICIT 改为 LLM_PARSED）；确认卡不再期待“修改参数/重新选区域”。
  - `frontend/scripts/e2e-chat-regions.mjs` C 分支改为对话地址+半径（“深圳大学附近 1200 米，推荐 3 家药店，服务半径 800 米”）；截图 `16-chat-address-region-sync.png`。
  - 删除旧截图 `docs/screenshots/03-precise-settings-drawer.png`、`16-precise-region-sync.png`；E2E 生成新截图 `03-dialogue-radius-updated.png`；README/demo-script/test-report 对应更新。

## 后端

- `backend/app/api/v1/regions.py`：移除 `POST /regions/geocode`、`POST /regions/administrative`、`POST /regions/address-buffer`；**保留 `POST /regions/drawing`**（地图圈选必需）。
- `backend/app/schemas/region.py`：删除 `GeocodeRequest/AdministrativeRequest/AddressBufferRequest`，仅保留 `DrawingRequest`。
- **保留** `RegionService` 与 Region Skill（`region.resolve_administrative`、`region.resolve_address_buffer`、`region.use_current_drawing`）供 Agent 对话解析和任务使用；移除的是“手动填写详细地点”的精准设置 HTTP 接口，不是 Agent 的对话式地点解析能力。
- 测试 `backend/tests/api/test_regions.py`：原来 3 个走已删除 HTTP 接口的用例改为 `container.region_service` 服务层验证（仍覆盖 geocode 缺 key 报错、地址缓冲、行政区边界）；新增 `test_removed_precise_settings_region_http_routes_are_gone` 断言三条路由 404。

## 验证

- 后端 Ruff 通过；全量 pytest：**309 passed, 1 skipped, 2088 warnings（25.68 s）**（原 308 + 新增移除路由 404 用例）。
- 前端：typecheck 通过、lint 0 warnings、Node 测试 10 passed、build 通过（JS **1,439.65 kB / gzip 490.76 kB**；CSS 61.84 kB / gzip 11.40 kB；比上轮 JS 1,454.61→1,439.65 kB 减少约 15 kB）。
- 最新服务（backend job `pwsh-19064ce171f343b4`、frontend job `pwsh-f2969e4274a3424c`）上：
  - 新 `e2e-mock.mjs` **ALL GOOD**：初始无移除元素；右键取消选中通过；对话半径→1000（LLM_PARSED）、count=3 保留；任务 `task_1051a51c133749f7` 结果通过；仅现状任务 `task_7d5f5ed5e5104d6f` 通过；刷新恢复通过。
  - 单独验证对话地址分支（原 C 分支）：上下文 `已选区域：广东省深圳市南山区深圳大学(公交站) · 地址 + 半径 | 半径 800m | 新增 3 家 | REAL`，未自动建任务。
  - `POST /api/v1/regions/geocode|administrative|address-buffer` 实测返回 404；`/regions/drawing` 全量测试通过。
  - `e2e-hello` 本轮未重跑（前轮通过）；真实河南 E2E 本轮未跑（仍受公共 OSM API 网络限制）。

## 备注

- 审计数据仍在后端 store / turnAudit（可用于调试与 API），只是前端 UI 不再展示。
- `onMapContextMenu` 只在浏览态取消选中；若结果页的 task layers 仍含 region 图层，取消的是当前草稿/选中区域（regionStore 区域覆盖），不会删除已完成任务或任务图层；如需清空任务结果可返回/重新开始。

## 第二轮精简（用户验收续）

用户进一步要求：

- 删除输入区底部的 **开始分析** 按钮；只保留 AI 回复卡片（`RegionConfirmCard`）里的「开始分析」按钮让用户点击；在输入框回复“开始分析/确认/执行”等文本命令仍兼容。
- 删除快捷提示词：`推荐 3 家药店`、`只分析现状`、`What-if 1 / 2 / 3 家`、`阈值 1.2 公里`。
- 删除数据模式提示 `REAL：只使用真实数据；获取失败会明确失败，绝不静默改用 MOCK。`
- 删除底部说明 `Enter 发送，Shift+Enter 换行。发送只做「解析区域 + 地图定位 + 参数回显」；点击「开始分析」或回复“开始分析”确认后才创建任务。`
- 删除前端数据模式选择器（`REAL · 真实数据 / MOCK · 模拟演示 / AUTO · 优先真实`）与上下文条里的数据模式 chip。
- 删除后端 **AUTO（优先真实）** 数据模式及自动降级为 MOCK 的逻辑。

实现：

- `frontend/src/components/chat/ChatComposer.vue`：移除 `quickPrompts`/快捷栏、`start-analysis` 按钮、模式 select、`dataModeHint`、`flow-hint`；输入区仅保留文本框 + 发送按钮；`sendDisabled` 仍处理解析/创建中状态；Enter 发送、Shift+Enter 换行仍有效。
- `frontend/src/components/chat/ContextStatusBar.vue`：移除 `ctx-mode` chip 与 `modeTitle`；上下文条只显示区域/半径/新增数量。
- `frontend/src/stores/agent.ts`：`defaultDataMode()` 仅接受 `MOCK` 或默认 `REAL`（不再接受 `AUTO`）；`dataMode` 仍作为不可见的内部请求字段（默认来自 `VITE_DEFAULT_DATA_MODE`，本地 `.env` 为 REAL），用于 API 兼容/评测 MOCK 场景。
- `frontend/src/api/types.ts` `DataMode = 'REAL' | 'MOCK'`；`vite-env.d.ts`、`utils/format.ts` 移除 AUTO 标签；残留 fallback 文案从“AUTO 降级”改为“数据模式降级”。
- 后端：
  - `domain/enums.py::DataMode` 删除 `AUTO`；
  - `schemas/task.py`、`schemas/agent.py`、`agent/skills/task_skills.py`、`agent/skills/analysis_skills.py` 的 dataMode Literal 只允许 REAL/MOCK（AUTO 请求返回 422）；
  - `application/task_service.py` 支持列表 REAL/MOCK；
  - `application/map_data_service.py::acquire` 删除 AUTO 自动降级/`allow_auto_mock_fallback` 分支：REAL 失败直接抛 `DATA_PROVIDER_ERROR`，绝不自动切 MOCK；MOCK 仍可按 API 显式调用（测试/评测/演示用）；
  - `core/config.py` 删除 `allow_auto_mock_fallback`；`/health` 删除 `autoMockFallbackAllowed`；`backend/.env.example` 删除 `ALLOW_AUTO_MOCK_FALLBACK`；
  - `application/report_builder.py` 删除 AUTO 文案/降级披露；`agent/graph/nodes.py` 删除自动降级发布与 AUTO 限制文案；事件枚举 `data_mode_fallback` 作为历史兼容保留但不再会产生。
- E2E 更新：
  - `e2e-mock.mjs` 增加 `page.route('**/api/v1/agent/chat/stream')` 拦截，把测试请求 `dataMode` 固定为 `MOCK`（仅测试脚本，产品 UI 无数据模式开关）；断言快捷栏/模式 select/提示/底部开始按钮/`ctx-mode` 均不存在；初始上下文不再含 REAL；确认按钮改用对话内 AI 确认卡片 `confirm-start`。
  - `e2e-real-chat.mjs` 删除模式 select 操作和上下文 REAL 断言。

验证：

- 后端 Ruff 通过；全量 pytest：**308 passed, 1 skipped, 2048 warnings（23.89 s）**（原 309：移除 2 个 AUTO fallback 用例 + 新增 1 个 AUTO 请求被拒绝用例；警告数随旧用例移除下降）。
- 前端：typecheck / lint / Node 测试 10 项 / build 通过；JS **1,436.39 kB / gzip 489.87 kB**；CSS 61.84 kB / gzip 11.40 kB。
- 重启最新服务（backend job `pwsh-6b747b12f7d244e5`、frontend job `pwsh-10b922c2522d4802`）后 `e2e-mock.mjs` **ALL GOOD**：
  - 初始无 quick chips / mode select / mode-hints / flow-hint / 底部开始按钮 / ctx-mode；
  - 右键取消选中、对话改半径 1000m（`LLM_PARSED`）、AI 确认卡 `confirm-start` 开始任务；
  - 任务 `task_2fb35afe9e2d4fef` 结果通过；仅现状任务 `task_969e34f662524991` 通过；刷新恢复通过；
  - 由于前端无数据模式选择，MOCK E2E 通过请求拦截强制 `dataMode=MOCK`，不改变产品行为。
- `/health` 不再返回 `autoMockFallbackAllowed`，`configuredDataMode=REAL`。

## 第三轮精简（用户验收续 2）：删除上下文状态条

用户指出“区域：未选择 / 半径 默认 800m / 新增数量待解析”仍在，要求删除。

- 删除 `frontend/src/components/chat/ContextStatusBar.vue`；`WorkspaceView.vue` 不再渲染上下文状态条；左栏只保留对话区（历史消息/区域确认卡/澄清卡）+ 任务过程 + 输入框。
- E2E 适配：`e2e-mock.mjs`、`e2e-chat-regions.mjs`、`e2e-real-chat.mjs`、`e2e-hello.mjs`、`e2e-chat-dialog.mjs`、`e2e-henan-auto.mjs` 不再等待 `.context-bar`/`ctx-*`，并新增“上下文状态条/ctx-chip 数量为 0”的断言；`e2e-mock.mjs` 的参数回显断言改读对话回复与 AI 确认卡文本，右键取消选中改断言确认卡 detach + 地图 region 图层消失；`e2e-chat-regions.mjs` 的“只分析现状”改为对话输入而非已删除的快捷 chip。
- 验证：前端 typecheck / lint / Node 测试 10 项 / build 通过（JS **1,433.62 kB / gzip 488.98 kB**；CSS 60.16 kB / gzip 11.15 kB）。
- 重启后的最新服务上：
  - `e2e-mock.mjs` **ALL GOOD**（初始无 context-bar/ctx-chip；右键取消选中；对话改半径；任务 `task_2326baaadfff4050`；仅现状 `task_049b614052c048df`；刷新恢复）
  - `e2e-hello.mjs` **ALL GOOD**（Enter 发送 + 友好寒暄 + 未创建任务，且确认上下文状态条已移除）
- 后端本轮无改动；沿用上一轮全量 **308 passed, 1 skipped, 2048 warnings**。

## 第四轮：初次进入地图定位到当前位置

用户要求“刚进去地图是定位到当前位置”。

- `AMapMapCanvas.vue`：地图初始化和 MouseTool 准备好后调用 `locateInitialPosition()`；仅在**没有选中区域且没有任务结果**时请求 `navigator.geolocation.getCurrentPosition`（`enableHighAccuracy: true, timeout: 8000ms, maximumAge: 5min`）；成功时把浏览器 WGS84 坐标用 `wgs84ToGcj02` 转成 GCJ-02，再 `setZoomAndCenter(15.3, [lng, lat])`；根节点增加 `data-geolocated="true|false"` 便于自动化验证。
- `VectorMapCanvas.vue`（内置 SVG 兜底）：同样在初始挂载时请求定位；成功后将 `center` 设为当前经纬度的 world 坐标并设置本地缩放（8,000,000），根节点 `data-geolocated` 同步。
- 定位成功后隐藏 `map-empty` 空状态引导面板（`showEmpty` 增加 `!userLocated`），这样用户进入就能看到当前城市/街道地图；如果用户拒绝授权、定位超时、浏览器不支持或非安全上下文，则静默保留默认中心与空状态引导，不影响地图/绘制/后续解析。
- 仅在初始进入（无区域/无结果）时定位一次，不做持续 watch；用户选择/解析区域或任务结果出现后，已有 `fitToContent` 逻辑优先；定位回调里也再次检查 `regionStore.current` / `taskStore.result`，避免覆盖后来选择的区域。
- 验证：用 Playwright `geolocation: {latitude: 39.9042, longitude: 116.4074}` + `permissions:['geolocation']` 打开 `/workspace`，`data-geolocated=true` 且 `.map-empty` 消失；截图 `docs/screenshots/00-location-initial.png` 可见地图已居中北京（天安门/王府井一带）、缩放 15.3。普通 E2E（无 geolocation 权限）仍通过：`e2e-mock.mjs` ALL GOOD，无 console error。
- 前端 build 更新：JS **1,436.13 kB / gzip 489.87 kB**；CSS 60.16 kB / gzip 11.15 kB。

### 当前位置光标

用户要求当前位置应有光标。已在高德与内置矢量地图定位成功后绘制**蓝色圆点 + 白色描边 + 淡蓝光晕 + “我的位置”标签**：

- `AMapMapCanvas.vue`：`userLocationMarker = new amapApi.Marker({position:[gcjLng,gcjLat], map, anchor:'center', title:'我的位置', zIndex:200, content: inlineHtml})`；重复定位时 `setPosition`；组件卸载时 `setMap(null)` 清理。
- `VectorMapCanvas.vue`：`userLocation` 保存 WGS84 经纬度，`userLocationScreen` 随平移/缩放实时映射到屏幕坐标；SVG 中绘制蓝色圆点、光晕与“我的位置”标签（`pointer-events="none"`，不拦截地图拖拽/点击/右键）。
- 验证：Playwright 模拟北京定位 (39.9042, 116.4074) + geolocation 权限，`data-geolocated=true`、`我的位置` 文本出现、`.map-empty` 隐藏；截图 `docs/screenshots/00-location-initial.png` 可见蓝色圆点在王府井附近，缩放 15.3。未授权定位时不会显示该标记，默认地图/E2E 流程不受影响。

### 定位精度改进

用户反馈定位不够准确。浏览器 Geolocation（尤其桌面 WiFi/IP）本身可能只有城市/街区级精度；已做以下增强：

- **新鲜定位**：`enableHighAccuracy: true, timeout: 10000, maximumAge: 0`（不再使用 5 分钟缓存）。
- **高德 Geolocation 插件 + 浏览器定位双通道**：
  - 浏览器 `navigator.geolocation`：WGS84 → GCJ02 后应用；
  - AMap `AMap.Geolocation` 插件（`convert: true`，结果已是 GCJ02；`noIpLocate: 1` 禁用 IP 粗定位；不显示 AMap 默认按钮/标记）；
  - **按 accuracy 择优**：先到的结果显示，后到的 `accuracy` 更小（更精确）时覆盖粗定位；`accuracy` 未知（0）不会覆盖已有精确结果；
  - 两者都失败/拒绝授权时保留默认中心。
- **精度可视化**：圆点旁标签显示 `我的位置 · 约 ±{accuracy} m`（≥1000 米显示 km），并在地图上画出半透明精度范围圈（高德 `AMap.Circle` / 矢量 SVG 圆）；精度越差圈越大，用户可直观判断是否可信。
- 根节点新增 `data-user-accuracy` 便于自动化检查。
- 验证：Playwright `geolocation: {latitude:39.9042, longitude:116.4074, accuracy:25}`，输出 `GEOLOCATION-ACCURACY: 25 LABEL: 我的位置 · 约 ±25 m`，无 console error；截图已更新显示精度圈/±25 m 标签。
- 说明：桌面电脑没有 GPS 时，系统定位精度受 WiFi/网络位置服务限制；如果仍偏差较大，可尝试在系统/浏览器允许精确位置，或（后续可做）手动拖动“我的位置”校正/重新定位。前端不支持直接访问 GPS 原始数据，只能依赖浏览器/高德返回的 `accuracy`。
