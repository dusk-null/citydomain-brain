# CityDomain Brain 代码审计与架构重构报告

日期：2026-12-26  
基线提交：`1860eb4 feat: complete analysis workflow, reports and history UX`  
范围：`backend/app`、`frontend/src`、相关测试与配置；不改变既有 HTTP API 与业务行为。

## 一、项目结构审计

### 1.1 现有分层

后端共约 3.1 万行 Python：

| 层 | 文件数 | 约行数 | 职责 |
|---|---:|---:|---|
| `api` | 9 | 548 | FastAPI 路由、参数校验、响应封装 |
| `application` | 32 | 8972 | 用例编排、DTO、会话/任务服务、报告导出 |
| `domain` | 12 | 994 | 参数、枚举、设施数量规则、任务/区域模型 |
| `infrastructure` | 6 | 1581 | SQLite、执行器、事件发布、依赖装配 |
| `providers` | 10 | 2482 | 高德、OSM、Mock、DEM 适配器 |
| `spatial` | 24 | 4841 | 覆盖、候选、路网、优化算法 |
| `agent` | 48 | 10992 | 意图/区域解析、对话图、工具循环、技能与规划 |
| `applications` | 5 | 360 | 行业应用策略（默认 PHARMACY） |
| `core` / `schemas` | 10 | 444 | 配置、异常、中间件、API Schema |

前端共约 1.4 万行 TypeScript/Vue，主要集中在：

- 地图引擎：`VectorMapCanvas.vue`、`AMapMapCanvas.vue`；
- 状态：`agent`、`task`、`region`、`map`、`geolocation` stores；
- 结果展示：`ResultPanel`、`MetricSummary`、`CandidateDetail` 等；
- 对话交互：确认卡、解析卡、历史分析、输入框。

### 1.2 依赖与边界检查

使用 AST 对 `backend/app/**/*.py` 的 `app.*` import 做静态分析，结果：

- 模块级循环依赖：**0**。
- `domain` 对外层（application / infrastructure / providers / api / agent）的 import：**0**。
- `application` import `infrastructure` / `providers` / `api`：**0**。
- 逆向依赖仅集中在：
  - `infrastructure.container`：组合根，负责装配所有实现，允许依赖 agent/application；
  - `schemas.agent`：对 `application.agent_dto` 的薄导出，低风险；
  - `providers.osm` / `providers.mock`：少量 spatial 几何工具复用，低风险。

结论：**当前分层边界整体成立，未发现阻断级架构违规**。主要债务在“大文件职责混合”和“同一规则/交互在多个实现中重复”，而不是整个架构方向错误。

### 1.3 代码热点（重构前）

后端最长函数：

| 函数 | 约行数 | 问题 |
|---|---:|---|
| `agent.graph.optimization_nodes.run_optimization` | 565 | 优化流程、指标、建议数量、图层证据在一个函数内 |
| `agent.graph.evidence_nodes.build_evidence` | 464 | 证据包拼装职责偏多 |
| `spatial.accessibility.walking.build_walking_network` | 433 | 路网构建、阻抗、DEM/交通处理混杂 |
| `spatial.candidates.generator.generate_candidates` | 365 | 候选生成/评分流程偏长 |
| `providers.osm.client._fetch_overpass_bundle` | 364 | OSM 请求、解析、缓存职责交织 |
| `spatial.optimization.road_multiobjective.solve_road_multiobjective` | 340 | 多目标建模细节较多 |

前端热点：

- `VectorMapCanvas.vue` 1558 行、`AMapMapCanvas.vue` 1469 行：渲染、交互、右键菜单、绘制校验、提示、定位兜底和状态清理混在一起；
- `agent.ts` 648 行：对话状态、恢复、确认、草稿更新、位置上下文多职责；
- `ResultPanel.vue` 700 行：结果展示、导出、指标/候选/What-if 分页。

## 二、风险分级问题清单

### P0（阻断级）

本次审计未发现已确认的阻断级分层/循环依赖问题。

### P1（应优先处理，已处理）

| ID | 问题 | 风险 | 处理 |
|---|---|---|---|
| P1-1 | 两套地图引擎重复实现右键菜单、取消、绘制提示、任务结果清理 | 修改一处漏另一处，行为漂移 | 抽取 `useMapContextMenu` composable |
| P1-2 | 自动预算“覆盖全满不应仅因距离改善推荐新增”的规则、阈值、来源码和文案写在优化节点中 | 业务规则散落，魔法数字 `0.999999` 多处重复 | 收口到 Domain `facility_count.py` 策略函数/常量 |
| P1-3 | 历史分析摘要字段构造约 70 行代码放在 `TaskService` 中 | 任务生命周期服务承担读模型投影职责 | 抽到独立 `application/task_history.py` 读模型 |
| P1-4 | 前端任务状态文案与 badge 颜色映射在多个组件重复 | 改一处漏另一处 | 统一 `utils/format.ts::statusText/statusBadgeClass` |

### P1（尚未处理，建议下一轮）

| ID | 问题 | 建议 |
|---|---|---|
| P1-5 | `optimization_nodes.run_optimization` 565 行 | 拆为 `resolveCountPolicy`、`solveWalkingOrEuclidean`、`reconcileSuggestion`、`evaluateSelection` 等纯函数/小服务；本次已先抽出完整覆盖策略 |
| P1-6 | `walking.py` 1725 行（路网构建、坡度、交通、覆盖矩阵、评价） | 按“网络构建 / 阻抗 / 矩阵评价”拆分模块，保留 `walking` 公共入口 |
| P1-7 | `report_export.render_markdown` 148 行、报告字段键分布在多个 f-string | 抽为 `_render_key_metrics`、`_render_parameters`、`_render_report_sections`、`_render_candidate_appendix` |
| P1-8 | 两套地图组件仍 1400+ 行 | 下轮按引擎适配层/渲染层/绘制状态层继续拆；本轮只抽走了共享交互策略 |

### P2（可维护性改进）

- `application.agent_chat_service`、`agent_chat_map`、`agent.conversation.nodes` 仍偏大；
- `providers.osm.client` / `amap.client` 请求参数和超时仍有部分默认值散落；
- `api` DTO 与前端 `api/types.ts` 字段变更多，建议引入 OpenAPI 生成或契约测试；
- 业务错误码、事件名仍是跨前后端字符串约定，可逐步统一到共享契约表；
- 缺少依赖架构 CI 检查、真实外部服务冒烟测试和性能压测。

## 三、已完成的重构（本轮实施）

### 3.1 地图交互公共策略：`useMapContextMenu`

新增：`frontend/src/composables/useMapContextMenu.ts`

从 `VectorMapCanvas.vue` 与 `AMapMapCanvas.vue` 移除重复实现，统一管理：

- 右键菜单状态与定位；
- 绘制中右键 -> 弹出「取消」；
- 已有区域/已完成结果右键 -> 弹出「取消」；
- 点击「取消」才执行：取消绘制或清理草稿、区域、任务结果并返回工作区；
- 点击外部 / Esc 只关闭菜单；
- 绘制校验失败的本地提示及定时消失；
- 已完成任务清理条件 `COMPLETED/FAILED/CANCELLED` 与结果存在判断。

耦合变化：

```text
before: VectorMapCanvas ─┐
                         ├─ duplicate stores/router/reset logic
        AMapMapCanvas   ─┘

after:  VectorMapCanvas ─┐
                         ├─ useMapContextMenu ─ stores/router
        AMapMapCanvas   ─┘
```

地图组件保留各自的引擎渲染、坐标转换、MouseTool/SVG 事件；公共业务交互不再由引擎复制。

### 3.2 Domain 规则收口：完整覆盖率判断

修改：`backend/app/domain/facility_count.py`、`backend/app/agent/graph/optimization_nodes.py`

新增 Domain helpers / constants：

- `FULL_COVERAGE_MIN_RATIO = 0.999999`
- `SUPPRESSED_FULL_COVERAGE_BASIS = "AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"`
- `is_full_coverage(...)`
- `suppress_auto_facility_for_full_coverage(...)`
- `full_coverage_walking_rationale()`

行为保持不变：

- 面积覆盖率、需求代理覆盖率、真实步行路网基线覆盖率均满 100% 且为 `AUTO_ESTIMATED` 时，业务建议为 0，不因出行距离小幅改善推荐新增；
- 用户显式请求预算不自动改写（`allow_travel_only` 默认保持）；
- 欧氏降级路径复用同一判定函数。

消除了优化节点中重复出现的 `0.999999`、来源码字符串和 rationale 文案，让策略可单点测试、后续可配置化。

### 3.3 历史分析读模型：`task_history.py`

新增：`backend/app/application/task_history.py`  
修改：`backend/app/application/task_service.py`

`TaskService.list_task_history` 现在只负责：

1. 取 `store.list_tasks()`；
2. 传 region/result lookup、epoch、sessionId、分页参数；
3. 返回读模型结果。

摘要字段的投影、默认展示名、参数来源、错误信息、空值兼容都移入 `build_task_history(...)`。TaskService 文件从 402 行降至 328 行（去除重复投影逻辑）。

### 3.4 前端状态文案统一

修改：`frontend/src/utils/format.ts`、`TaskProgress.vue`、`TaskHistoryPanel.vue`

新增 `statusBadgeClass`，`statusText` 兼容字符串状态。任务进度与历史分析不再各自维护一套：

- `COMPLETED`/`FAILED`/`WAITING_CLARIFICATION`/`CANCELLED` 文案；
- badge 颜色映射。

## 四、消除的硬编码

| 原硬编码 | 处理 |
|---|---|
| `0.999999` 判定满覆盖 | `FULL_COVERAGE_MIN_RATIO` 常量 + `is_full_coverage` |
| `"AUTO_ESTIMATED_SUPPRESSED_FULL_COVERAGE"` 多处重复 | `SUPPRESSED_FULL_COVERAGE_BASIS` 常量 |
| 完整覆盖 rationale 长文案重复 | `full_coverage_walking_rationale()` |
| 两套地图右键菜单/取消/结果清理条件重复 | `useMapContextMenu` 单一实现 |
| 任务状态文案与 badge class 重复 | `format.statusText` / `format.statusBadgeClass` |
| 历史摘要字段拼装散落在 TaskService | `task_history._summary_item` 读模型 |

保留的稳定内部常量（不过度配置化）：

- `DEFAULT_MAP_LOCATION`（北京默认地图中心）；
- 沙箱默认超时、算法版本号、稳定事件/状态枚举值；
- 纯计算阈值、默认参数等已有 Settings/Application 策略配置。

## 五、新增/修改测试

本轮无业务行为更改；新增一个 Domain 策略单元测试，其余依赖现有回归：

- 新增：`tests/api/test_agent_auto_count.py::test_full_coverage_walking_policy_is_domain_owned_and_requires_all_three_coverage_gaps_closed`，验证 AUTO/显式预算、三项覆盖率任一未满、rationale 归属；
- 后端全量：`708 passed, 1 skipped`（含历史、导出、完整覆盖、绘制区域保持、零药店选址、工具循环旧 regionId 回归）；
- 前端全量类型检查、ESLint、单元测试、构建；
- 确定性 Playwright E2E：`59/59 checks`：
  - 右键菜单需点击「取消」才取消；
  - 已完成分析的结果清理；
  - 重新绘制不使用旧 LLM regionId；
  - 历史分析列表与重新打开；
  - 零既有药店等业务链路。

## 六、尚未解决的问题与后续计划

1. **P1-5 / P1-6 / P1-7 / P1-8**：见上表，需在下一轮继续拆分；不要一次性大改，按“先补 characterization tests，再移动代码”的节奏做。
2. **真实外部服务验证**：自动化测试使用隔离 MOCK/替身；上线前需用真实高德、DeepSeek、OSM 跑一次绘制→确认→分析→导出。
3. **配置化边界**：部分错误/状态字符串和 provider 默认参数仍为代码常量；按需迁移到 Settings/配置，不建议把稳定内部常量全量外置。
4. **物理数据清理**：历史列表是进程/浏览器会话级临时视图；SQLite 旧任务明细不自动删除，若需控制磁盘请配置保留策略/维护脚本。
5. **未提交状态**：本报告与重构改动在此次审计工作区中，尚未单独 commit；请 review 后提交。

## 七、验收结论

本轮完成了 **1 个前端共享交互策略抽取 + 1 个 Domain 规则收口 + 1 个 Application 读模型拆分 + 1 组状态展示映射统一**，没有改变 HTTP API、GIS 计算和业务规则，未发现模块级循环依赖；现有自动化测试通过。

架构方向正确，不需要重写项目；下一阶段优先拆 `optimization_nodes`、`walking.py`、`report_export` 和地图引擎组件，继续在测试保护下渐进演进。
