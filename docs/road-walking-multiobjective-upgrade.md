# CityDomain Brain V3.1 — 药店选址：真实路网可达性与多目标空间优化升级

> 本文件是本次升级的**审计报告 + 算法设计 + 数据质量说明 + 真实区域对比实验**。
> 结论只来自当前代码、真实 SQLite 任务结果与真实 OSM/AMap 数据快照；没有使用虚构人口、
> 虚构建设用地或任意固定候选间距来“制造”结果。

## 1. 审计结论（升级前）

### 1.1 实际持久化的真实任务

升级前最新的完整 REAL 任务（区域“新乡站附近 2000 米”，约 12.56 km²）：

```text
taskId: task_0c0e6c7abdff4a14
prompt: 分析当前位置2km内药店分布
dataMode: REAL
areaCoverageRatio: 0.950113（95.0%）
demandProxy baselineCoverageRatio: 0.970812（97.1%）
facilityCount: 120
demandPointCount: 208

suggestedFacilityCount: 3  ← AUTO_ESTIMATED/请求预算
candidateCount: 21         ← 真实候选点生成数
requestedFacilityCount: 3 ← 传给 MCLP 的预算 k
selectedFacilityCount: 2  ← MCLP 实际选中
selectedCandidateIds: cand_016, cand_021
optimization.status: OPTIMAL
objectiveValue: 3.250002
```

审计 SQLite 中 60 条持久化结果（38 REAL、22 MOCK）后确认：

- “建议新增 3 家”是 `newFacilityCount` 自动面积配额/请求预算；
- “2 家”是 `selectedFacilityCount`（MCLP 实际选中），不是候选点生成数；
- 该任务真实生成 `candidateCount=21`，不是 2；
- 旧前端地图默认只画“被选中”的候选点，因此肉眼只看到 2 个 marker，进一步混淆了
  “建议数量 / 候选点数量 / 选中数量”；
- 没有发现“真实生成候选点只有 2 个”的已完成任务；旧版应披露的是
  **selected=2，candidate pool=21，requested/suggested=3**。

### 1.2 为什么只选中 2 家，而且两个点很近

旧版主模型是欧氏距离 MCLP（`backend/app/spatial/optimization/mclp.py::solve_mclp`）：

```text
max  Σ_i w_i y_i
s.t. y_i <= Σ_{j: dist_euclidean(i,j) <= T} x_j
     Σ_j x_j <= k
     x_j, y_i ∈ {0,1}
```

- `w_i` 是尚未被既有药店欧氏覆盖的代理需求权重；已覆盖需求的 `w_i=0`；
- `k=3` 是**预算上限**，不是必须选满 3 个；
- 该任务剩余未覆盖权重仅 3.250002（12 个需求点）；
- `cand_016` 与 `cand_021` 各自单独就能覆盖全部 12 个剩余需求点，
  What-if 显示 k=1 / k=2 / k=3 的目标值都为 3.250002，覆盖率都到达 100%；
- 因此 k=3 时 C-SAT 对“只选 1 个”或“选 2 个零边际候选”存在大量同目标解，
  旧模型没有第二、第三目标或点成本，返回了 2 个；
- 两者是同一网格列相邻行的格点，欧氏间距约 172 m；单点评分中的
  `demandDensity` 用的是服务半径内**全部**需求权重（含已覆盖需求），
  无法识别二者“冗余覆盖”；旧目标函数也没有任何候选间分散性/重叠惩罚。

结论：问题不是“候选点只有 2 个”，而是
**旧目标只有单一增量覆盖，缺少考虑路网、出行成本、最差可达性和服务重叠的次级目标；
旧 UI 又把选中数量展示得像候选数量。**

### 1.3 旧版路网在哪里使用

升级前唯一的路网主流程（`backend/app/spatial/accessibility/network.py`）：

1. `build_road_graph()`：将**所有** `highway=*` 线串投影到 UTM，取相邻几何顶点作为节点，
   边长作为无向边权重；不区分 motorway/footway/foot=no，也不读取 road 自身的
   bridge/tunnel/layer 标签；
2. `_snap()`：用 KDTree 吸附到最近**节点**（不是道路边），默认最大 500 m；
   吸附连接距离被丢弃、不计入总距离；
3. `_covered_nodes()`：NetworkX Dijkstra（cutoff=阈值）只输出“是否可达”，不输出距离；
4. 结果只作为 `metrics.networkAccessibility` 辅助诊断与辅助网络 MCLP；
   **主覆盖、主候选生成、主 MCLP、What-if 全部仍是欧氏距离**；
5. 该任务旧网络辅助口径：baseline 0.841969 → 旧欧氏选中后0.874957；
   辅助网络 MCLP 独立选出3个 `cand_006,cand_017,cand_021`（覆盖率0.896718），
   但**不替换欧氏主解**。旧报告/前端只显示 bool 级提示，不展示平均/最差出行距离。

河流、铁路、高速公路、桥梁/隧道在旧路网中被同等对待；候选点不是道路边采样的，
而是欧氏未覆盖区网格中心，旧版甚至可能选出不通道路的候选点。

### 1.4 建议数量问题

`backend/app/domain/facility_count.py::estimate_new_facility_count` 旧公式：

```text
k = ceil(max(1, min(12, area_km2 × 0.45 ÷ (π × (threshold_m/1000)^2))))
```

它只依赖面积和半径，不考虑覆盖、需求、候选、路网或边际收益。升级前只是将其在
覆盖/需求都100%时整体抑制为0，未结合真实路网边际收益。
新版同时保留：建议、原始候选、最终候选、请求预算、实际选中为**不同字段**。

## 2. 升级后的完整调用链

```text
generate_candidates (Agent WorkflowNodes)
  1. generate_demand_grid()
       - 250m 网格中心（点数上限1800自适应）
       - 需求锚点=AMap居住类POI；w_i=0.25+0.75*(count_i/max_count)
       - 非真实人口；仅相对代理强弱
  2. 欧氏 CoverageResult（仅面积覆盖率/现状面积参照）
  3. _build_ws_walking_network()
       - OSM roads（保留 foot/access/sidewalk/highway/bridge/tunnel）
       - OSM waterways（水体多边形）
       - OSM bridges/tunnels + walking_barriers（railway/barrier）
       - 过滤不可步行 highway/access/foot；排除无桥穿水边、无桥/隧穿铁路/围栏边
       - 图边权=真实道路几何长度（米）
  4. 预计算现状需求路网盲点（facility→demand Dijkstra），
     以“可吸附且未覆盖”的需求权重作为道路边长采样优先项
  5. generate_walking_candidate_seeds()
       - 在真实道路边按面积/候选上限/配置得到的 spacing 采样
       - 过滤区域、水体、既有药店最小间距
       - 与候选间距是采样设计，不是优化器里人为拉开距离
  6. generate_candidates()
       - REAL + 可用步行网络：真实道路边采样种子 → 硬约束过滤 → 单点评分
       - MOCK/无真实步行网络：显式标记 EUCLIDEAN_FALLBACK，旧网格生成保留
  7. compute_walking_accessibility()
       - 需求/既有药店/候选点全部吸附最近道路**边**
       - 吸附连接距离计入总距离，不可吸附点不计算伪步行距离
       - 全部设施/候选到需求的路网最短路矩阵
       - 现状/候选覆盖关系、距离、TT、质量与未吸附/不可达披露
  8. run_optimization()
       - REAL + 可用步行路网 → solve_road_multiobjective()（主模型）
       - 否则 → 现有 solve_mclp() 欧氏降级（显式字段/限制）
       - 分层字典序 CP-SAT；产出 what-if / 选中点 / 评估指标
  9. evaluate_walking_selection() / selectedEvaluation
       - 选中后覆盖率、平均/最差出行距离、服务重叠、
         每推荐点边际贡献、候选间需求覆盖Jaccard/路网距离
 10. build_evidence / persist_result / layer_builder / report_builder
       - 结构化证据、候选解释、walking盲区/新增覆盖图层、报告文本
 11. Frontend
       - MetricSummary/ResultPanel/WhatIfTable/CandidateDetail
       - map layers：步行盲区、新增后步行覆盖、候选/选中/需求/现状服务区
       - 前端只展示后端事实；不从建议数量生成坐标/ marker
```

## 3. 数学模型与升级后的优化规则

### 3.1 图、距离、时间

步行图 $G=(V,E)$：

- 边 $e=(u,v)$ 权重 $l_e$ = 道路折线几何长度（米）；
- OSM `highway` 过滤 motorway/trunk/construction 等；显式 `foot/access` 受限时排除，
  foot=yes/sidewalk 可覆盖；`bridge/tunnel` 标签保留；
- 无 bridge/tunnel 且穿水体多边形的边从图中排除；与 railway/barrier 线交叉且无桥隧
   的边排除；门/闸口标签缺失可能低估连通性，结果中披露为 DEGRADED；
- 点 $x$ 吸附到最近道路边 $e_x$，吸附距离 $s_x$；不可吸附时距离为 `null`（不是0）；
- 路网距离：

$$
d_{ij}=s_i+\min(\text{path along }G\text{ from }snap(i)\text{ to }snap(j))+s_j
$$

- 估算步行时间：

$$
t_{ij}=\frac{d_{ij}}{1.25\ \mathrm{m/s}}\ /\ 60\quad \text{分钟}
$$

固定步速 1.25 m/s = 4.5 km/h，只用于相对比较；不包含坡度、过街等待、拥堵、
个人差异或实时导航。`None` 表示未吸附/跨分量不可达，绝不填0或改写成直线距离。

> 注（2026-12-25 升级）：本节描述的是 2.0.0 版基础阻抗。现行步行网络为 3.1.0：
> 已将台阶/路面/坡度系数与 `highway=crossing` 过街等待纳入阻抗，支持轮椅可达模式，
> 并对 ≤ 阈值的连通分量间隙做虚拟桥接、超阈值按原因披露不可达；
> 坡度支持 DEM 采样，实时路况可选接入高德交通态势（机动车口径代理并显式披露）。
> 详见 [walking-impedance-v3.2-and-standalone-solvers.md](walking-impedance-v3.2-and-standalone-solvers.md) 与 [walking-dem-and-realtime-traffic.md](walking-dem-and-realtime-traffic.md)。

### 3.2 需求覆盖矩阵

现状需求加权覆盖率：

$$
C_0=\frac{\sum_i w_i\,\mathbf 1[\min_{f\in F} d_{if}\le T]}{\sum_i w_i}
$$

候选点 $j$ 覆盖需求 $i$ 当且仅当 $d_{ij}\le T$；选中集合 $S$ 后：

$$
C(S)=\frac{\sum_i w_i\,\mathbf 1[\min(\min_{f}d_{if},\min_{j\in S}d_{ij})\le T]}{\sum_i w_i}
$$

增量覆盖权重 $G(S)=\sum_i w_i x_i$，其中 $x_i=1$ 表示需求 $i$ 被候选选中后
从“不满足阈值”变为“满足阈值”。需求 $i$ 的代理权重仍来自住宅类 AMap POI，
不是真实人口。

### 3.3 分层字典序多目标 CP-SAT

决策变量：

- $y_j\in\{0,1\}$：是否选择候选 $j$；
- $x_i\in\{0,1\}$：未覆盖需求 $i$ 是否被选中候选覆盖；
- $z_{ij}\in\{0,1\}$：需求 $i$ 分配给候选 $j$ 以计算加权出行距离改善；
- $u_{ij}\in\{0,1\}$：需求 $i$ 的最差距离由候选 $j$ 服务（p-Center 代理）；
- $D$：最差路网距离（毫米整数缩放）；
- $p_{jl}\in\{0,1\}$：选中候选对共同覆盖惩罚的线性化变量。

约束：

$$
\sum_j y_j\le k,\quad x_i\le\sum_{j:d_{ij}\le T} y_j
$$

阶段1（主目标，与 MCLP 同义但用真实路网矩阵）：

$$
\max \sum_i w_i x_i
$$

阶段2（MCLP 最优覆盖不劣化后，p-Median 出行距离改善代理）：

$$
\min \sum_i\sum_j w_i(d_{ij}-b_i) z_{ij},\quad
z_{ij}\le y_j,\quad \sum_j z_{ij}\le1
$$

仅对既有设施 $b_i$ 有路网距离的需求纳入距离比较；`d_ij >= b_i` 的不分配。

阶段3（覆盖/加权距离不劣化后，p-Center 最差距离）：

$$
\min D,\quad
D\ge b_i+\sum_j(d_{ij}-b_i)u_{ij},\quad
u_{ij}\le y_j,\quad \sum_j u_{ij}\le1
$$

（没有可用候选改进的需求保留基线 $b_i$；同样只比较基线可算需求。）

阶段4（前三者不劣化后，服务重叠最小化）：

$$
\min\sum_{j<l} O_{jl}p_{jl},\quad
O_{jl}=\sum_i w_i\,\mathbf1[j\text{ 覆盖 }i \wedge l\text{ 覆盖 }i],\quad
p_{jl}\ge y_j+y_l-1
$$

阶段4不是固定距离的“分散阈值”，而是需求覆盖集合的共同覆盖权重。若两个候选覆盖
不同需求、即使空间靠近也不被无故惩罚；若覆盖高度重合、即使空间相距一定距离也可能
被惩罚（由目标函数决定，不是人为拉开）。

**没有简单将所有指标加权相加**。目标按字典序依次优化，每阶段都加入上一阶段最优值
约束；因此覆盖优先，出行成本和最差可达性只在保覆盖前提下改善，服务重叠只作为
最后的无差异 tie-break。求解状态、每阶段完成情况、选择的候选（`stageSelections`）
与目标 breakdown 全部写入 `optimization`。

分层优化仍在预算约束 $\sum y_j\le k$ 下运行：若请求 3 家但只有 2 个可行候选，
最多只能选 2 个；结果保留 `candidateShortfall/selectionShortfall`，警告明确说明，
**不伪造第3个候选或第3个推荐点**。若额外候选没有边际覆盖/距离收益，
允许实际选中少于 k。

### 3.4 建议新增数量

字段语义：

| 字段 | 含义 |
|---|---|
| `requestedFacilityCount` | 用户请求/自动初始预算 k（原 `newFacilityCount`） |
| `rawCandidateCount` | 原始采样/网格尝试数，未执行阶段为 `null` |
| `candidateCount` | 硬约束过滤/几何校验后的真实候选点数 |
| `selectedFacilityCount` | 优化器实际选中的候选点数 |
| `suggestedFacilityCount` | 业务建议数量，按数据驱动的边际收益校正 |

`AUTO_ESTIMATED` 且真实路网可用时（`facility_count` 旧面积配额不再是决策者）：

- 运行多目标模型后，若存在实际选出的候选且
  `路网覆盖增益 > 0` 或 `加权平均出行距离改善 > 0.01m` 或 `最差出行距离改善 > 0.01m`，
  则 `suggestedFacilityCount = 本次实际选出的数量`，来源
  `WALKING_NETWORK_MARGINAL_BENEFIT`；
- 否则 `suggestedFacilityCount = 0`，来源
  `AUTO_ESTIMATED_SUPPRESSED_NO_WALKING_BENEFIT`；
- 面积覆盖率只是 Euclid 面积参照，不与路网覆盖率混用；
- 用户显式/LLM 指定的数量不被自动改写，仍是用户请求预算；实际选中不足时如实报告。

`MOCK` 或真实步行网络不可用时：显式 `EUCLIDEAN_FALLBACK`，
保留旧面积/欧氏 reconciliation，但结果字段、UI、报告都标记降级，不声称步行优化。

## 4. 候选点与数据质量

### 4.1 新的候选来源与约束

- 候选来自真实 OSM 可步行道路边按面积/候选项配置得到的 spacing 采样；
- 预先计算既有药店步行网络盲点，优先选择“可吸附且现状未覆盖”的需求影响区域；
- 过滤：区域外、水体/缓冲、距既有药店最小间距、无效几何、异常坐标、重复点；
- 采样 spacing 是候选池大小的设计变量，不是优化器硬约束，也不会生成不在道路上的
  “虚坐标”；
- `generationSource`：`ROAD_NETWORK_EDGE_SAMPLE` / `UNCOVERED_AREA_GRID` /
  `UNCOVERED_AREA_REPRESENTATIVE_POINT`；`locationNature` 明确
  `POTENTIAL_SPATIAL_CANDIDATE_NOT_BUILDABLE`：
  候选是潜在空间位置，不是可建设地块、产权或规划许可。

### 4.2 OSM Provider 与数据质量

- 数据源：OSM Overpass 实时优先；失败/空回退 OSM API 0.6（仍 REAL，失败显式、不静默 MOCK）；
- 现在保留 road tags：`highway, foot, access, sidewalk, bridge, tunnel, layer, service, ...`；
- 现在额外请求/入库 `railway` / `barrier` 线性要素（可选 dataset `walking_barriers`）；
- 水体多边形来自 OSM waterways；桥梁/隧道来自 road tags + 既有 bridge/tunnel dataset；
- 元数据包含 provider、retrievalMethod、采集时间、bbox、provenance、质量状态和许可；
- 运行结果 `metrics.walkingAccessibility.dataQuality` 明确：
  - `roadFeatureCount`、`eligibleWalkFeatureCount`、
  - `excludedFeatures`（按 foot/access/highway 原因计数）、
  - `waterPolygonCount`、`waterBlockedEdgeCount`、
  - `bridgeEdgeCount`、`tunnelEdgeCount`、
  - `barrierFeatureCount`、`barrierBlockedEdgeCount`、
  - `warnings`、`walkSpeedMps`、网络节点/边/连通分量/悬挂节点比例。
- 解释边界：OSM 缺标签不等于现实无桥/无步道；门/闸口、立体交叉、缺失道路等级/限速
  可能造成低估或误差；无独立无障碍/坡度数据；需求是住宅类 POI 密度代理非人口。
  所有这类不确定性进入 `limitations`，UI 和报告展示，不隐藏。

## 5. 真实区域对比实验

同一真实后端、同一地点（新乡站）与同一 AMap/OSM 数据快照族：

### 5.1 2 km（约 12.56 km²）任务

| 指标 | 升级前 `task_0c0e6c7abdff4a14` | 升级后 `task_09e3a0986ab84708` |
|---|---:|---:|
| 数据模式 | REAL | REAL |
| 现有药店数 | 120 | 120 |
| 欧氏面积覆盖率 | 95.0113% | 95.0113% |
| 欧氏需求代理基线覆盖率 | 97.0812% | 97.0812% |
| 真实步行路网现状覆盖率 | 84.1969%（旧节点图辅助） | 81.4680%（边吸附步行图，主模型） |
| 选中后/新增后路网覆盖率 | 87.4957%（旧欧氏选中集合的旧图复评）；辅助网络MCLP 89.6718% | 88.9292%（新主模型） |
| 平均出行距离 | 旧版未产出距离（不可用） | 455.205 → 440.110 m（改善15.095m） |
| 最差出行距离 | 旧版未产出距离（不可用） | 1610.917 → 1358.248 m（改善252.668m） |
| 新旧服务重叠 | 旧版未产出 | 14.1153% |
| 候选点数 | 21 | 24 |
| 请求/建议新增 | 3 / 3 | 3 / 3（路网边际收益） |
| 实际选中 | 2（`cand_016,cand_021`） | 3（`cand_001,cand_002,cand_011`） |
| 目标值语义 | 欧氏增量权重 3.250002 | 路网增量权重 8.307693；另有出行改善等分层指标 |
| 路网模型 | 无（仅网络辅助 MCLP） | `ROAD_MULTI_OBJECTIVE_CP_SAT` |

升级后 2km 数据质量：

```text
walking network: 1123 nodes / 1236 edges / 11 connected components
largest component: 1048 / 1123 = 93.3215%
dead-end ratio: 8.6376%
eligible walk features: 178 / 178
bridge edges: 54; tunnel edges: 4
water polygons: 5; water edges excluded without bridge tag: 2
barrier/railway lines: 135; barrier crossing edges excluded: 3
demand snapped: 204 / 208 = 98.0769%; unsnapped 4 (SNAP_DISTANCE_EXCEEDED)
facilities snapped: 120 / 120; candidates snapped: 24 / 24
max/mean demand snap distance: 494.684m / 90.569m
fixed speed: 1.25 m/s; baseline mean/worst estimated time: 6.069 / 21.479 min
quality status: DEGRADED（跨连通分量、障碍标签缺失可能低估；显式披露）
```

选中点组合边际（来自真实结果 `selectedEvaluation.perCandidate`）：

- `cand_001`：单独覆盖3.019231权重；对其它选中点边际仍3.019231（9个需求点）；
- `cand_002`：单独覆盖3.980769；组合边际2.615385（7个需求点；有1.365384权重与既有服务重叠）；
- `cand_011`：单独覆盖2.673077；组合边际2.673077（6个需求点）；
- 三个选中候选之间的需求覆盖 Jaccard 均为0；由于路网图有多个连通分量，选中点之间路网距离为 `null`（明确披露“跨分量/不可达”，不填0/不用直线冒充）；该点不影响新增覆盖和出行改善指标的有效距离计算。

### 5.2 1 km（约3.14 km²，欧氏面积覆盖100%）

升级后真实任务 `task_4057a6737bee44fc`：

| 指标 | 数值 |
|---|---:|
| 欧氏面积覆盖率 | 100.0%（3.14 km²） |
| 欧氏需求代理基线覆盖率 | 100.0%（52/52需求点） |
| 真实步行路网现状覆盖率 | 94.1919%（33.909094 / 36.000003权重） |
| 自动初始预算/业务建议/实际选中 | 1 / 1 / 1 |
| 路网覆盖率（新增后） | 98.6111%（改善4.4192pp） |
| 平均出行距离 | 396.820 → 390.899 m（改善5.921m） |
| 最差出行距离 | 861.874 → 861.874 m（不劣化） |
| 与既有服务重叠 | 0% |
| 候选点数 | 24（全部道路边采样） |
| What-if k=2/k=3 | 覆盖率100%，平均351.131/370.491m，最差768.706m，重叠38.0%/71.8% |

这直接证明升级前只凭欧氏100%会建议不新增的逻辑已被修正：
**面积覆盖100%并不意味着步行可达性充分**；真实步行网络基线仍只有94.2%，
存在可量化改善空间，因此自动预算为1（用户未指定时）；当路网也无边际收益时才归零。

### 5.4 真实外部数据源失败时的显式降级验证

最终重跑校验时恰好遇到 OSM 实时源返回 `OSM_LIVE_UNAVAILABLE`（Overpass 与 OSM API
均未返回道路；属于外部数据源当时不可用，而非使用 MOCK 冒充）。任务
`task_fdd36d0990f64dad` 完成结果：

```text
dataMode: REAL（明确披露，未静默切换 MOCK）
optimization.analysisMode: EUCLIDEAN_FALLBACK
optimization.status: NO_UNMET_DEMAND
walkingAccessibility.available: false
walkingAccessibility.status: NO_WALKING_NETWORK
candidateCount: 0；selectedFacilityCount: 0；selectedCandidateIds: []
limitations: 明确说明真实步行路网不可用，主优化显式欧氏降级、未估算/未声称步行时间
```

说明在真实数据源失败时不会编造步行网络、步行时间或候选坐标；这验证了降级披露路径。
本文的升级后路网对比使用 OSM 可用时真实完成的 `task_09e3a0986ab84708`
（2km）与 `task_4057a6737bee44fc`（1km）。

### 5.3 旧任务旧选中集合在新步行口径下的复评（补充，不冒充旧版已有指标）

使用旧任务 `task_0c0e...` 保存的 OSM 图层重建新步行引擎（旧图层无 railway/barrier dataset，
所以比完整新模型少一层障碍过滤；结果仅用于同口径对照）：

| 旧选中集合 | 路网覆盖率 | 平均出行距离 | 最差出行距离 | 重叠率 | 选中间路网距离均值 |
|---|---:|---:|---:|---:|---:|
| 旧欧氏主解 `cand_016,cand_021` | 83.2642% | 基线507.352 → 507.352m（同集合改善0） | 2082.851 → 2082.851m | 0% | 749.086m（旧图，实际相邻） |
| 旧辅助网络 MCLP `cand_009,cand_001,cand_012` | 83.9724% | 507.352 → 480.370m（改善26.981m） | 2082.851 → 1888.217m | 0% | 跨分量不可达/未完整 |
| 升级后真实主解 `task_09e3...` | 88.9292% | 455.205 → 440.110m | 1610.917 → 1358.248m | 14.1153% | 跨分量不可用（明确披露） |

注意：旧版持久化 `networkAccessibility` 的平均/最差距离没有计算，表中“旧版未产出”不是0；
复评新指标时使用当前边吸附、障碍过滤（旧图层可重建部分）与统一固定步速，故与旧节点图
辅助覆盖率不是完全相同口径；主对比列仍列两类指标，不混写。

## 6. 可解释性输出

每个候选/最终推荐点现在至少包含：

- `candidateId`、`candidateIndex`、WGS84经纬度、`coordinateSystem`；
- `generationSource`、`locationNature`（潜在空间候选，不是可建设地块）；
- `walkingSnapped`、`walkingSnapDistanceMeters`、`walkingSnapReason`；
- `roadNetworkGainWeightStandalone`（单点新增路网覆盖代理权重）、
  `roadNetworkOverlapWithExistingWeight`；
- `nearestExistingRoadNetworkDistanceMeters`（跨分量/不可达为 null）；
- `recommendationMetrics.marginalCoveredWeightGivenOtherSelected`、
  `marginalNewDemandCountGivenOtherSelected`、`nearestAssignedDemandIndices`、
  `otherSelected[]`（路网距离+状态+需求覆盖Jaccard+重叠）；
- `scoreBreakdown/reasons/limitations` 仍保留，且评分道路邻近度已明确标注是欧氏
  几何邻近度，不是步行距离；
- 整体 `selectedEvaluation`：路网覆盖前后、平均/最差出行距离改善、新旧服务重叠、
  候选间需求覆盖Jaccard、路网距离均值/最小值/可用对数，以及 `travelComparisonNote`
  说明仅共同可达需求比较均值/最差，新增可达需求单独列 `newlyReachable`。

报告与前端：

- `MetricSummary`：显示建议新增、实际候选、选中/请求预算、步行路网基线覆盖率、
  基准平均/最差距离、选中后路网覆盖率；
- `ResultPanel`：新“真实步行路网多目标评价”卡片、吸附率、排除障碍边、质量警告、
  选中前后覆盖率/平均/最差/重叠；
- `CandidateDetail`：步行吸附、路网覆盖权重、与既有服务重叠、组合边际贡献、
  与其他推荐点路网距离/重叠；
- `CandidateList`：区分单点评分、候选池、实际选中、建议数量；
- `WhatIfTable`：按 `analysisMode` 显示路网覆盖率、平均/最差出行距离、重叠；
- （历史记录）地图曾新增 `walking_blind_spots` 与 `walking_after_coverage` 图层；2026-12-25 已按产品要求与 `demand_proxy` 一并移除，当前仅保留 `walking_slopes` 图层。所有坐标来自后端 GeoJSON，前端不生成推荐坐标。

## 7. 测试覆盖（新增/更新）

新增 `backend/tests/spatial/test_walking_multiobjective.py`：

1. 边吸附、吸附连接计入、道路最短路比直线长、固定步速时间；
2. 河流无桥阻断、bridge=yes 恢复；railway/barrier 交叉阻断、tunnel 恢复；
3. 无法吸附点披露 `unsnapped`、`None` 不伪装、步行网络缺失不产出步行时间；
4. MCLP 路网覆盖增益优先；p-Median 距离 tie；p-Center 最差距离 tie；
5. 服务重叠 tie-break（不使用固定距离阈值）；
6. 用户请求3家仅2个可行候选：selected=2、shortfall=1、不伪造；
7. 覆盖100%但存在出行距离改善允许推荐；无任何改善时 `NO_UNMET_DEMAND`；
8. 候选存在但无路网链接、无候选等状态与缺失距离处理；
9. 新旧服务重叠、跨分量路网距离为 null 且明确披露；
10. 共同可达需求均值比较（新增可达需求不把均值伪造成变差）；
11. 道路边候选种子在真实道路边上、位于区域内、不过度堆在短边中点；
12. 候选审计计数一致（新增 road seeded 测试）。

既有测试均保留通过；新增 `test_tasks` 验证 MOCK 明确欧氏降级且不伪造步行。

### 测试执行结果（最终）

```text
后端 ruff check app tests: All checks passed!
后端 pytest tests -q --disable-warnings -p no:cacheprovider:
  510 passed, 1 skipped, 2530 warnings in 18.07s

前端 npm run typecheck: 通过
前端 npm run lint: 通过
前端 npm test: 29 passed, 0 failed
前端 npm run build: 通过
  dist CSS 77.97 kB / JS 851.25 kB / build 3.54s

E2E:
  test:e2e（acceptance）: 31 checks / 31 passed（最终一次外部OSM不可用，
    验证 EUCLIDEAN_FALLBACK + 降级披露分支）；另一次 OSM 可用运行
    33 checks / 33 passed（验证 WALKING_NETWORK 主模型、摘要卡、
    步行盲区图层与候选点步行解释分支）
  test:e2e:geo: 22 checks / 22 passed
  test:e2e:focus: 27 checks / 27 passed
  test:e2e:location: 24 checks / 24 passed
  pageErrors 均为 []
```

## 8. 变更文件清单

后端新增：

```text
backend/app/spatial/accessibility/walking.py
backend/app/spatial/optimization/road_multiobjective.py
backend/tests/spatial/test_walking_multiobjective.py
```

后端修改：

```text
backend/app/spatial/candidates/generator.py
backend/app/spatial/optimization/mclp.py
backend/app/agent/graph/nodes.py
backend/app/application/workspace.py
backend/app/application/report_builder.py
backend/app/application/layer_builder.py
backend/app/application/map_data_service.py
backend/app/providers/osm/client.py
backend/app/main.py
backend/tests/spatial/test_candidate_audit.py
backend/tests/api/test_tasks.py
```

前端修改：

```text
frontend/src/api/types.ts
frontend/src/components/analysis/MetricSummary.vue
frontend/src/components/analysis/ResultPanel.vue
frontend/src/components/analysis/CandidateDetail.vue
frontend/src/components/analysis/CandidateList.vue
frontend/src/components/analysis/WhatIfTable.vue
frontend/src/components/analysis/AnalysisChart.vue
frontend/src/components/map/AMapMapCanvas.vue
frontend/src/components/map/VectorMapCanvas.vue
frontend/src/components/map/LayerControl.vue
frontend/src/stores/map.ts
frontend/e2e/acceptance.mjs
```

## 9. 已知边界

- 步行图是 OSM 可见道路的无向图；未建模坡度、过街等待、道路等级速度差异、实时拥堵/
  施工/临时封闭、个人步速、无障碍设施；固定1.25 m/s只用于相对比较；
- OSM 桥梁/隧道/门闸/barrier 标签缺失或几何未共享节点可能断开网络或被过滤；
  被排除的无桥穿水/铁路交叉边逐条计数并警告；网络多连通分量时跨分量距离 = null，
  不伪造、不用欧氏替代步行口径；
- 候选点由道路边采样 + 盲点需求优先产生，不是地块、产权或规划许可；LBS 需求代理
  仍来自住宅类 POI 密度（锚点可能受 API 分页上限影响），不是真实人口；
- 旧 `metrics.networkAccessibility` 仅为向后兼容辅助诊断保留；主模型与主口径是
  `metrics.walkingAccessibility`、`optimization.analysisMode`；
- 真正需要“可建设地块/土地用途/规划审批”数据才能进行可落地选址；本版本只提供
  **可解释、可验证的潜在空间候选与路网可达性优化**，不替代实地踏勘；
- 本报告与真实任务数据来自本次运行时的外部 OSM/AMap 数据快照，后续重跑可能因
  OSM/AMap 数据、缓存或网络状态变化而不同；算法与质量披露行为确定性一致。
