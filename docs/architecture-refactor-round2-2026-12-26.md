# CityDomain Brain 第二轮渐进式架构重构报告

日期：2026-12-26  
基线 HEAD：`1860eb4 feat: complete analysis workflow, reports and history UX`  
本轮不提交 Git commit；第一轮未提交改动已完整保留。

## 1. 原有问题及原因

### P1-1 `optimization_nodes.run_optimization` 过大

原方法约 565 行，同时负责：

- 候选/需求/欧氏距离矩阵准备；
- 道路路网可达性调用和自动建议数量判定；
- MCLP / 路网多目标求解调用；
- 候选选中标记、What-if 场景；
- 建议数量校正；
- 警告、摘要、候选 payload 和审计字段组装。

原因：几轮功能迭代都直接追加到同一方法，算法求解、Domain 业务建议和响应 DTO 组装没有边界。

### P1-2 `walking.py` 职责过多

原文件约 1755 行，混合：

- 步行常量、数据类型；
- 标签/路面/坡度/过街/交通阻抗；
- 几何与桥梁/连通分量辅助；
- OSM 道路构建步行图；
- 吸附、最短路、覆盖矩阵；
- 方案评价和候选种子生成。

原因：步行网络是本项目多轮新增能力（坡度/DEM、实时路况、虚拟桥接、独立 p-Median/p-Center）的集中落点，算法函数逐步叠加但没有按依赖层拆分。

### P2-1 `report_export.render_markdown` 过长

原函数约 148 行，同时负责报告元数据、关键指标、参数、完整章节、限制和候选点附录。

### P2-2 地图组件内部职责

第一轮已抽出公共右键菜单 composable；两套地图仍各自持有投影数学、覆盖物样式/层级等纯配置与计算。

## 2. 重构前后模块结构

### 2.1 P1-1 优化节点

```text
before
OptimizationNodesMixin.run_optimization (565 行)
  ├─ 欧氏距离矩阵
  ├─ 求解器调用/selected flags
  ├─ walking 选点评测 + 独立 solver
  ├─ What-if payload
  ├─ 业务建议数量判定
  └─ candidate payload / summary / warnings

after
agent/graph/optimization_nodes.py       仅流程编排（run_optimization 336 行）
agent/graph/optimization_euclidean.py   欧氏距离分块矩阵
agent/graph/optimization_payloads.py    demand/scoring/audit/candidate/summary/warnings DTO
agent/graph/optimization_scenarios.py   What-if 场景投影
agent/graph/optimization_selection.py   选中标记、walking 评价、独立 solver
domain/optimization_recommendation.py   建议新增数量业务规则（纯 Domain）
domain/facility_count.py                自动预算/完整覆盖策略常量与判定
```

### 2.2 P1-2 Walking

```text
before: spatial/accessibility/walking.py (1755 行，全部职责)

after:
spatial/accessibility/walking.py             兼容导出入口（70 行）
spatial/accessibility/walking_model.py       常量/算法配置 + SnapResult/WalkNetwork（123 行）
spatial/accessibility/walking_impedance.py   标签/过街/坡度/交通因子（438 行）
spatial/accessibility/walking_geometry.py    几何/桥梁/连通分量辅助（131 行）
spatial/accessibility/walking_builder.py     build_walking_network（474 行）
spatial/accessibility/walking_access.py      吸附/最短路/覆盖矩阵（420 行）
spatial/accessibility/walking_evaluation.py  方案评价/候选种子（241 行）
```

`walking.py` 保持原模块入口和公开函数/常量名称，现有调用方不需要修改。

### 2.3 P2-1 报告渲染

`report_export.py` 中 `render_markdown` 由 148 行降为 23 行编排，拆为：

- `_render_overview`
- `_render_key_metrics`（55 行）
- `_render_parameter_details`（26 行）
- `_render_report_sections`（16 行）
- `_render_limitations`
- `_render_candidate_appendix`（30 行）

报告最终 Markdown 输出保持不变。

### 2.4 P2-2 地图内部纯逻辑

新增：

- `utils/vectorMapProjection.ts`：Web-Mercator 经纬度 ↔ 世界坐标、缩放 clamp、投影类型；
- `utils/amapOverlayStyles.ts`：高德覆盖物 zIndex、Polygon/Line 样式配置。

地图组件只保留页面状态、事件和引擎调用；未强行统一 AMap MouseTool 与 SVG 引擎的底层 API。

## 3. 新增、修改、删除的文件

### 新增

后端：

- `backend/app/agent/graph/optimization_euclidean.py`
- `backend/app/agent/graph/optimization_payloads.py`
- `backend/app/agent/graph/optimization_scenarios.py`
- `backend/app/agent/graph/optimization_selection.py`
- `backend/app/domain/optimization_recommendation.py`
- `backend/app/application/task_history.py`（第一轮延续）
- `backend/app/spatial/accessibility/walking_model.py`
- `backend/app/spatial/accessibility/walking_impedance.py`
- `backend/app/spatial/accessibility/walking_geometry.py`
- `backend/app/spatial/accessibility/walking_builder.py`
- `backend/app/spatial/accessibility/walking_access.py`
- `backend/app/spatial/accessibility/walking_evaluation.py`
- `backend/tests/domain/test_optimization_recommendation.py`

前端：

- `frontend/src/composables/useMapContextMenu.ts`（第一轮）
- `frontend/src/utils/amapOverlayStyles.ts`
- `frontend/src/utils/vectorMapProjection.ts`
- `frontend/tests/unit/mapUtilities.test.ts`

文档：

- `docs/architecture-refactor-round2-2026-12-26.md`

### 修改

- `backend/app/agent/graph/optimization_nodes.py`
- `backend/app/application/report_export.py`
- `backend/app/domain/facility_count.py`
- `backend/app/application/task_service.py`
- `backend/app/spatial/accessibility/walking.py`
- `backend/tests/api/test_agent_auto_count.py`
- 第一轮已修改的 `frontend/src/components/chat/TaskProgress.vue`、`TaskHistoryPanel.vue`、`frontend/src/utils/format.ts`、两个地图组件与 `backend/app/application/task_history.py` 等。

### 删除

无文件删除。`walking.py` 原实现内容迁出后保留兼容 facade；`optimization_nodes.py` 中私有 `_run_standalone_walking_solvers` 保留兼容别名并由新模块实现。

## 4. 每个模块的职责

| 模块 | 职责 | 依赖方向 |
|---|---|---|
| `optimization_nodes.py` | 优化阶段编排：读取 state、调用求解、写 workspace、发布事件 | Graph → application/domain/spatial |
| `optimization_euclidean.py` | 欧氏距离分块覆盖矩阵、需求覆盖 mask | 只依赖 numpy |
| `optimization_payloads.py` | 候选/需求/评分/警告/摘要等纯 DTO 组装 | Graph → spatial 对象的只读属性 |
| `optimization_scenarios.py` | What-if 多预算方案投影 | Graph → walking 评价 + MCLP 输出 |
| `optimization_selection.py` | 选中候选标记、路网选中评价、独立 p-Median/p-Center 对照 | Graph → spatial |
| `optimization_recommendation.py` | 建议新增数量业务规则与原因码 | Domain → facility_count；无框架依赖 |
| `walking_model.py` | 步行常量、阈值和数据类型 | 仅依赖 dataclass/networkx 类型 |
| `walking_impedance.py` | 标签/过街/坡度/路况阻抗因子 | → walking_model |
| `walking_geometry.py` | 线/面规范化、桥隧与分量辅助 | → walking_model |
| `walking_builder.py` | 构建步行路网图 | → model/impedance/geometry + spatial network |
| `walking_access.py` | 吸附、Dijkstra、覆盖矩阵与评价 | → model/builder 数据类型 |
| `walking_evaluation.py` | 选中方案指标评价、候选种子 | → model |
| `report_export.py` | 报告格式编排 + 渲染分块 | application，纯结果读取 |
| `vectorMapProjection.ts` | 矢量地图投影纯函数 | 无 Vue/stores 依赖 |
| `amapOverlayStyles.ts` | 高德覆盖物样式常量 | 无 Vue/stores 依赖 |

## 5. 依赖关系与架构约束

本轮重构后再次执行 AST 依赖检查：

```text
Domain → 外层违规依赖：0
Application → Infrastructure / Providers / API 违规依赖：0
模块级循环依赖：0
```

关键约束：

- `optimization_recommendation` 只依赖 `facility_count`，不依赖 LangChain、LangGraph、FastAPI、地图 SDK 或具体存储；
- Graph 节点仍通过既有 `AnalysisState`、`TaskWorkspace`、Skill Registry 和 Application Service 交互；
- `walking.py` 兼容入口不反向依赖 Agent；GIS 模块不依赖 Agent/前端；
- 未改变 Agent 工具循环、确认流程或任务 API 契约。

## 6. 硬编码治理

| 位置 | 处理 |
|---|---|
| 步行常量/阈值/权重/因子 | 集中到 `walking_model.py`，原值不变；稳定算法常量不迁移为环境变量，避免过度配置化 |
| 建议数量阈值 `1e-9`、`0.01` 与来源码 | 集中到 `optimization_recommendation.py` 常量；来源码常量在 `facility_count.py` |
| 候选/场景/警告中的固定字符串与 DTO 字段 | 收口到对应 payload/scenarios 模块，避免节点内重复字面量 |
| AMap 覆盖物 zIndex/样式 | 集中到 `amapOverlayStyles.ts` |
| 矢量投影常量与 clamp | 集中到 `vectorMapProjection.ts` |

未把所有字符串、版本号和超时都搬到配置文件：稳定的内部算法常量保留在 Domain/model 中，运行参数继续走既有 Settings。

## 7. 重复逻辑治理

1. **两套地图右键交互**：统一在 `useMapContextMenu.ts`（第一轮），两个地图组件只渲染菜单并传入引擎取消回调。
2. **独立步行 solver**：原来在 `optimization_nodes.py` 顶部；迁移到 `optimization_selection.py`，保留兼容 wrapper 供原导入路径使用。
3. **报告渲染**：关键指标、参数、章节、限制、候选附录各自一个渲染函数，Markdown/Word/PDF 共用同一源内容。
4. **候选/场景/警告构建**：从 `run_optimization` 抽为单一职责函数，不再在主流程内重复字段拼装。
5. **任务状态文案**：统一到 `format.statusText/statusBadgeClass`（第一轮延续）。

## 8. 测试执行结果

### 后端

```text
Ruff check app tests：All checks passed
pytest tests：711 passed, 1 skipped
```

重点回归：

- 新 Domain 建议规则单元测试：3 项通过；
- walking 相关：
  - `test_walking_multiobjective.py`
  - `test_walking_provider_integration.py`
  - `test_walking_slope_layer.py`
  共 26 项通过；
- 优化/自动数量/完整覆盖/导出/历史/任务接口等回归通过；
- `test_p_median_p_center.py` 7 项通过（包含兼容导入路径验证）。

### 前端

```text
typecheck：通过
ESLint：通过
Vitest：7 个测试文件、34 项通过
Node 测试：通过
build：通过
交互 E2E：59/59 checks 通过
```

## 9. GIS 算法一致性验证

### Walking 拆分

对原始 `walking.py` 与 6 个新模块做 AST 对比：

```text
原始顶层符号：49
新模块覆盖：49
缺失：0
AST 改变：0
```

所有常量和数值、函数体、类定义保持原样；只移动位置并显式声明依赖。原始 `walking.py` 作为兼容入口继续导出原有公开 API。

### 优化流程

- 欧氏距离分块矩阵、路网多目标调用、候选标记、What-if 和 warning 输出均有既有 API/空间回归测试；
- 新 Domain `optimization_recommendation` 的 3 项单元测试覆盖：满覆盖抑制、步行边际收益建议、无选中候选归零；
- 既有 `test_full_coverage_recommendation.py` 继续验证完整任务结果 `suggestedFacilityCount=0`、selected=0、`NO_UNMET_DEMAND`；
- 既有 `test_agent_auto_count.py` 验证自动/显式预算与完整覆盖 Domain 策略；
- 没有使用近似算法替换任何 GIS 算法，没有修改坐标转换、距离单位或缓存逻辑。

### 报告渲染

重构前后对本地数据库 8 个任务结果调用 `render_markdown(task,result,candidates)`，输出 **8/8 字节一致**；Markdown/Word/PDF/JSON 导出测试通过。

## 10. 尚未解决的问题

1. `run_optimization` 从 565 行降至 336 行，但仍包含求解器闭包、walking/network 分支和流程数据准备；下一轮可继续抽出 solver adapter / network evidence 编排。
2. `walking_builder.py` 474 行、`walking_impedance.py` 438 行、`walking_access.py` 420 行仍偏大，但各自职责已单一；先保持稳定，不继续为了行数拆碎。
3. 地图组件仍 1400 行左右；本轮只抽出投影纯函数和覆盖物配置，剩余渲染/绘制事件职责下一轮在 characterization tests 保护下继续拆分。
4. `report_export` 已分块，但报告字段仍是松散 dict 键，下一轮可定义 report view model/dataclass，不改变 API 输出。
5. 真实高德/DeepSeek/OSM 外部链路仍需真实环境冒烟，不能仅凭自动化测试宣称 GIS 结果完全正确。
6. 第一轮与本轮改动都尚未 Git commit；当前工作树还包含未提交的架构重构改动。

## 11. 下一轮优化建议

1. 为 `run_optimization` 引入轻量级 solver adapter 抽象，继续抽出网络证据/求解器调用段，目标 <250 行；
2. 为 `walking_builder` / `walking_impedance` 增加基于固定合成图形的 golden 数值测试，再拆内部函数；
3. 报告渲染引入只读 view model，减少 `dict.get` 键散落；
4. 地图组件按“引擎适配 / 图层渲染 / 绘制状态”拆 composable，保持引擎 API 适配层独立；
5. 将架构边界检查加入 CI（禁止 Domain 外依赖、禁止跨层 Application 依赖），防止重构回归；
6. 真实环境完成一次端到端冒烟，再考虑提交和发布。
