# CityDomain Brain V3.1 — 第四阶段前端地图架构与交互治理报告

日期：2026-12-26  
基线：`HEAD = 1860eb4`；前三阶段修改均仍在未提交工作区，本轮未执行 reset/checkout/clean/commit。

## 1. 审计结论

- 前端已经采用 Pinia 管理业务状态，地图组件并未直接调用 HTTP API 或 SSE；
- VectorMapCanvas 与 AMapMapCanvas 仍较大，但第一、二轮已经抽出了地图公共右键菜单、图层 composable、投影纯函数和覆盖物样式；
- 本轮没有为了减少行数而重写地图组件，也没有强行统一 AMap 与 SVG 的底层绘制 API；
- 发现的生命周期问题集中在 **AMap 异步初始化和 MouseTool 插件加载与卸载竞争**，以及 **Vector/MapCanvas 异步回调缺少明确的 unmounted 保护**；
- 本轮只做生命周期修复和针对性的引擎边界测试，保持地图交互、坐标语义、图层行为与产品样式不变。

## 2. 原有架构问题

### 2.1 AMap 异步初始化竞争

1. `initMap()` 在 `await setupMouseTool()` 之后没有再次检查 `unmounted`；如果组件在此期间卸载，后续 `mapInstance.resize()` 和 `locateInitialPosition()` 仍可能被调度。
2. `setupMouseTool()` 的 10 秒超时 timer 没有在卸载时清除；插件延迟回调可能在组件卸载后继续执行。
3. 插件回调在组件卸载后仍可能尝试构造 `new amapApi.MouseTool(mapInstance)`；此时 `amapApi/mapInstance` 可能已经置空。
4. `onBeforeUnmount` 直接销毁地图，但没有显式调用 `mapInstance.off(...)` 和 `mouseTool.off('draw', ...)`；依赖 SDK 销毁的隐式清理不够可验证。
5. 初始化失败的 `.catch()` 可能在组件卸载后仍 emit `fallback`。
6. `locateInitialPosition()` 的 `finally` 在卸载后仍更新 `initialLocationPending`。

### 2.2 Vector 与 MapCanvas 异步保护不足

- Vector `locateInitialPosition()` 只检查 `rootRef.value`，没有明确的 `unmounted` 状态保护；延迟定位结果在卸载边界依赖 Vue ref 变空。
- `MapCanvas` 异步加载高德 SDK 后直接设置 `engine`/`fallbackReason`，没有组件卸载保护；延迟 reject 可能在卸载后 emit fallback。

### 2.3 状态与 API 现状

审计后确认：

- `useMapStore` 持有地图业务状态：`drawMode`、`selectedCandidateId`、图层 `visible`、`fitRequest`、`focusLocation`；
- `useTaskStore` 持有任务、结果、图层数据、加载/错误状态；
- `useRegionStore` 持有当前区域与绘制解析结果；
- `useGeolocationStore` 持有位置选择与浏览器定位结果；
- 地图组件只持有自己引擎实例、viewport、tooltip、ready、hover 等**引擎局部瞬态**；
- 没有发现需要新增 Pinia Store 的业务状态重复问题；本轮没有增加 Store。

## 3. 重构后的项目结构

保持既有边界，不做机械拆分：

```text
components/map/
  MapCanvas.vue              引擎选择、异步加载与 fallback 生命周期
  VectorMapCanvas.vue        SVG 渲染、交互、绘制、视口
  AMapMapCanvas.vue          AMap 实例、覆盖物、事件、MouseTool 适配
  LayerControl.vue           图层 UI
composables/
  useMapLayers.ts            图层可见性与图例视图
  useMapContextMenu.ts       两套引擎共享右键/提示/取消策略
stores/
  map.ts                     地图业务状态唯一所有者
  task.ts                    任务/结果/图层数据
  region.ts                  当前区域
  geolocation.ts             位置选择/浏览器定位
utils/
  vectorMapProjection.ts     矢量地图投影纯函数（第二轮）
  amapOverlayStyles.ts       AMap 覆盖物样式常量（第二轮）
  amapCoords.ts              WGS84 ↔ GCJ-02 专用转换
  mapDrawing.ts              绘制几何有效性
```

本轮没有增加没有明确职责的 Manager / Factory / Service；沿用现有组件、composable 和 Pinia Store。

## 4. 新增与修改文件

### 修改

- `frontend/src/components/map/AMapMapCanvas.vue`
  - 新增 `mouseToolSetupTimer` 生命周期管理；
  - 卸载时清除 timer、移除 map events、移除 MouseTool draw 事件；
  - `setupMouseTool()` 回调先检查 `unmounted`；
  - `initMap()` 在 `await setupMouseTool()` 后再次检查 `unmounted`；
  - 初始化 `.catch` 只在未卸载时 emit fallback；
  - 定位 `finally` 只在未卸载时更新 pending 状态。
- `frontend/src/components/map/VectorMapCanvas.vue`
  - 增加 `unmounted` 标志；
  - 异步定位在卸载后直接返回，finally 不再更新已卸载组件状态。
- `frontend/src/components/map/MapCanvas.vue`
  - 增加卸载保护；
  - 高德 SDK 异步成功/失败、AMap fallback 事件在卸载后忽略；
  - 不改变引擎 fallback 业务语义。

### 新增

- `frontend/tests/unit/mapLifecycle.test.ts`
- `docs/frontend-map-architecture-round4-2026-12-26.md`

### 未删除

没有删除任何文件；前三阶段文件完整保留。

## 5. 模块职责

| 模块 | 单一职责 |
|---|---|
| `MapCanvas.vue` | 引擎选择、高德 SDK 预加载、失败 fallback、UI 组合 |
| `AMapMapCanvas.vue` | 高德实例/覆盖物/MouseTool/地图 DOM 事件适配 |
| `VectorMapCanvas.vue` | 内置 WGS84 SVG 地图渲染、绘制与视口 |
| `useMapContextMenu.ts` | 两套引擎共享右键菜单、绘制提示、取消/清理策略 |
| `useMapLayers.ts` | 从任务图层生成可见图层/图例/bbox |
| `map.ts` | 地图业务状态唯一所有权 |
| `vectorMapProjection.ts` | 无 Vue/Store 依赖的投影数学 |
| `amapOverlayStyles.ts` | AMap 覆盖物样式/层级配置 |

## 6. 依赖关系

```text
MapCanvas
  ├─ amapLoader（仅 SDK 预加载）
  ├─ geolocationStore（位置展示）
  ├─ AMapMapCanvas（按需异步）
  └─ VectorMapCanvas（按需异步）

AMapMapCanvas / VectorMapCanvas
  ├─ mapStore / taskStore / regionStore / geolocationStore
  ├─ useMapContextMenu / useMapLayers
  ├─ engine-specific utils
  └─ API types only（不直接发 HTTP）

stores/task.ts → api/tasks, api/events, api/http
```

未新增前端循环依赖；MapCanvas 仍是两套地图组件的唯一编排者。

## 7. 状态管理变化

本轮没有迁移或新增业务 Store，原因是现有 Pinia 所有权已经清晰。变化仅在组件局部生命周期标志：

- AMap/Vector 增加 `unmounted`，只表示组件生命周期，不进入业务 Store；
- AMap 增加 `mouseToolSetupTimer`，只管理异步插件加载计时器；
- 状态归属保持：

| 状态 | 唯一所有者 |
|---|---|
| 当前引擎/fallbackReason/loading | `MapCanvas` 本地 UI 状态 |
| 绘制模式、选中候选、图层可见性、fit 请求、focus | `useMapStore` |
| 当前区域 | `useRegionStore` |
| 任务/结果/图层/任务错误 | `useTaskStore` |
| 浏览器位置与选定位置 | `useGeolocationStore` |
| AMap 实例、MouseTool、marker、viewport | AMap 组件本地，禁止进入 Store |
| SVG viewport、hover、pan 临时状态 | Vector 组件本地 |

没有引入互相依赖的新 watch。

## 8. 事件生命周期治理结果

### AMap

- 地图事件 `mousemove` / `mouseout` / `zoomend`：注册后卸载时显式 `off`，随后 `map.destroy()`；
- MouseTool `draw` 事件：卸载时 `off`，随后 `mouseTool.close(true)`；
- MouseTool 插件 10 秒 timer：卸载时 `clearTimeout` 并置空；
- 插件延迟回调：先检查 `unmounted`，不再构造 MouseTool；
- 异步 map 初始化：SDK 返回后、`nextTick` 后、`setupMouseTool` 后均检查 `unmounted`；
- 初始化错误：卸载后不再 emit fallback；
- 定位回调：卸载后不更新 pending 状态，不调用地图定位；
- 覆盖物 Map 和 refs 仍在地图销毁前清理。

### Vector

- `keydown` window 监听：原有注册/卸载成对保留；
- ResizeObserver：原有 disconnect 保留；
- 右键菜单 pointerdown/timer：沿用 `useMapContextMenu` 的成对清理；
- 本轮新增异步 geolocation 卸载保护。

### MapCanvas

- 异步 SDK 加载成功/失败、fallback 事件均有卸载保护；
- 引擎切换仍通过 `v-if` 销毁旧子组件，不残留旧实例。

## 9. API 解耦结果

- 地图画布组件没有直接调用 HTTP/SSE；
- 任务轮询、SSE、取消仍由 `stores/task.ts` 和 `api/*` 负责；
- 地图只是订阅 taskStore/regionStore/geolocationStore；
- 本轮未修改 API 路径、SSE 事件协议、任务生命周期或请求取消机制；
- `MapLocationSearch` 的 API 调用保持原有服务边界，没有新增重复请求封装。

## 10. 类型治理结果

- 本轮没有为了类型统一重写 `api/types.ts` 或增加大量重复接口；
- 新增生命周期测试使用真实的 `AMapMapCanvas` 组件、Pinia、vue-router 与现有测试框架；
- 保留现有 `any` 仅用于 AMap SDK 外部对象边界，没有将 SDK 对象放入业务 Store 或 API 类型；
- 现有 WGS84/GCJ-02 坐标转换路径未改变。

## 11. 新增测试

`frontend/tests/unit/mapLifecycle.test.ts`（3 项通过）：

1. SDK 加载 promise 未完成就卸载组件：不构造 AMap.Map；
2. MouseTool 插件延迟回调与卸载竞争：已注销 map events、销毁 map，回调不再构造 MouseTool、不调用已销毁地图；
3. 正常销毁：调用 MouseTool close/off('draw')、地图 destroy，验证事件注销成对。

同时保留第二轮新增的：

- `mapUtilities.test.ts`：矢量投影往返、缩放 clamp、覆盖物样式（3 项）。

## 12. 全量测试结果

```text
TypeScript typecheck：通过
ESLint：通过
Vitest：8 个文件，37 项通过
Node 测试：通过
Frontend build：通过
确定性交互 E2E：59/59 checks，pageErrors=[]
```

后端本轮未修改；第三阶段最终基线仍为：

```text
后端 pytest：719 passed, 1 skipped
后端 Ruff：All checks passed
架构违规依赖 0，循环依赖 0
```

## 13. 遗留问题

1. `VectorMapCanvas.vue` / `AMapMapCanvas.vue` 仍是约 1400 行的大型引擎适配组件；本轮没有为了行数继续机械拆分；
2. Vector 的卸载后异步定位未增加组件级挂载测试，目前由 `unmounted` 逻辑保护；
3. MapCanvas 引擎加载成功/失败/切换尚未有独立组件级单元测试，E2E 覆盖现有主要交互；
4. geolocationStore 的 `pending` 是共享定位请求，不会因单个地图组件卸载而取消（避免影响其他并发消费者）；组件侧已忽略过期结果；
5. AMap 初始化失败后回退 Vector 的真实浏览器 SDK 冒烟仍需要在有 Key 的环境手工验证；
6. 前四阶段改动均尚未提交 Git。

## 14. 第五阶段建议

1. 在不改变交互的前提下，将 AMap 覆盖物渲染/事件适配逐步抽成 engine adapter，前提是先为覆盖物生命周期补 fake SDK 单测；
2. 为 Vector 的地图交互（pointer/wheel/key）补组件级测试，覆盖绘制取消、右键菜单、重复挂载；
3. 为 MapCanvas 增加引擎切换/加载失败/卸载的组件测试，并补真实 AMap SDK 冒烟；
4. 将 AMap SDK 外部对象从 `any` 收敛为最小本地 interface，不向业务层泄漏 SDK 类型；
5. 继续复用现有 Pinia 所有权，不新增 Store；只有出现新的跨页面共享业务状态再考虑提升；
6. 由负责人 review 前四阶段改动后，再统一提交。
