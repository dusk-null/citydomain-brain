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
