# 修复：新乡当前位置分析失败 DATA_INSUFFICIENT（OSM 道路缺失）

## 失败原因（任务 `task_7bc1e171bb6c4985`）

- 用户浏览器真实定位（前端上送）为约 `[114.0609675, 35.299038]`（新乡），区域正确解析为“我的位置附近 1000 米”（`USER_LOCATION`，面积约 3.14 km²）——位置 bug 已修复，这次任务区域没有错。
- `OSM_PBF_PATH` 指向的本地 PBF 是 `guangdong-261207.osm.pbf`（只覆盖广东省）；在新乡 bbox 内 pyrosm 查询返回 0 条道路/水系/桥隧（日志 features=0）。
- 按原有设计，本地 PBF 道路为空时会尝试公共 OSM API 0.6 `https://api.openstreetmap.org/api/0.6/map` 兜底；本次该域名连接超时（`ConnectTimeout`），重试 3 次共约 85 秒后仍失败。
- 原 `MapDataService._acquire_real` 对 `roads.feature_count == 0` 直接抛 `DATA_INSUFFICIENT`：“OSM 在分析区域内未返回道路数据，无法进行环境感知；未使用模拟数据替代”。
- 因为模式是 REAL，系统不会静默切 MOCK，所以任务失败；AMap 药店/需求 POI 在这之前已经获取到，但流程没有机会继续。

## 修复

- `application/map_data_service.py`：
  - 当 OSM `fetch_bundle` 成功返回但 `roads.feature_count == 0`：不再整体失败；追加明确 warning，**跳过道路密度、路网连通性诊断、道路可达性评分维度**，继续使用真实药店 POI、需求代理与欧氏距离完成覆盖/候选/优化；
  - 道路数据为空时不把空 ROAD 数据集塞进 `datasets`（避免网络可达性尝试）；waterways/bridges 仍按真实返回保留/为空；
  - 道路缺失时跳过 `fetch_walking_network_stats` 诊断，避免额外等待；
  - warning 原文：`OSM 在分析区域内未返回道路数据（本地 OSM PBF 不覆盖该区域，且在线 OSM API 不可用/超时）；本次跳过道路密度、路网连通性诊断与道路可达性评分维度，覆盖与候选评分仅使用药店 POI、需求代理与欧氏距离；未使用模拟数据替代`。
  - 如果 `fetch_bundle` 因本地 PBF 缺失/损坏等直接抛 `DATA_PROVIDER_ERROR`，仍按原行为失败（不会伪装数据）。
- `agent/graph/nodes.py::build_evidence`：在结果 `limitations` 中追加：
  `道路数据缺失（OSM 本地 PBF 不覆盖该区域且在线 API 不可用/超时）：本次未计算道路密度、路网连通性与道路可达性评分；覆盖与候选评分仅基于真实药店 POI、需求代理与欧氏距离，未使用 MOCK 数据替代。`
- `core/config.py` + `providers/osm/client.py`：
  - 默认 `osm_online_timeout_seconds` 30→12、`osm_online_max_attempts` 3→2，减少连接不可达时的等待（约 85s → 约 24s）；
  - 新增 `osm_online_failure_cooldown_seconds=300`：一次在线 API 失败后进入 300 秒冷却，后续任务快速跳过在线尝试并走显式道路缺失退化，不重复长时间等待。

## 验证

- 新增 `tests/api/test_osm_road_degradation.py`（1 项）：
  - 假 AMap 返回 4 个真实 POI、假 OSM 返回空 roads/waterways/bridges；
  - 任务 `dataMode=REAL` **COMPLETED**、`effectiveDataMode=REAL`、`fallback=None`、`dataQuality.isMock=False` & `overallStatus=DEGRADED`；
  - datasets 有 PHARMACY_POI 无 ROAD；environment `roadFeatureCount=0/roadLength=0` 且有“道路数据缺失”warning；limitations 含显式未使用 MOCK 的说明。
- 全量后端：**312 passed, 1 skipped, 2100 warnings（24.34 s）**，Ruff 通过。
- 真实数据复验（重启后端后，`/agent/chat` → REAL；同一新乡坐标 userLocation）：任务 `task_fc9e34156d9044e3` **COMPLETED**：
  - `effectiveDataMode=REAL`，dataQuality `DEGRADED`（道路缺失，不是 MOCK）；
  - 数据集：AMAP 药店 POI 2 条、AMAP 需求锚点 6 条、OSM 水系 0、桥隧 0、**无 ROAD**；
  - environment：`roadFeatureCount=0`，warnings 含“道路数据缺失：无法计算道路密度，候选点道路可达性维度不可用”；
  - 优化 `OPTIMAL`，面积覆盖率约 56.36%（真实 POI/需求代理/欧氏 800m 服务半径）；未使用任何模拟空间数据。

## 解释与限制

- 这次失败**不是当前位置选错**，而是本地数据文件只有广东省范围 + 公共 OSM API 当前网络连接超时，导致河南新乡没有真实道路数据；
- 现在即使没有道路，仍能完成**真实药店 POI 的欧氏覆盖分析**，但会明确标注 DEGRADED，且不计算道路密度/路网连通性/道路可达性评分；如需道路辅助指标，需要提供覆盖河南的本地 OSM PBF，或公共 OSM API 网络可达后重试（会按 `OSM_PBF_PATH`/在线兜底设置自动使用真实道路）；
- 用户区域 1km 内只检索到 2 家药店，样本少，结论代表性有限（数据集质量已标 DEGRADED）。
