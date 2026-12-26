# 步行 DEM 坡度采样与实时路况接入（步行网络 v3.1.0）

> 2026-12-25 · 对应代码：`backend/app/providers/elevation/client.py`、`backend/app/providers/amap/client.py`、`backend/app/application/map_data_service.py`、`backend/app/spatial/accessibility/walking.py`、`backend/app/agent/graph/network_nodes.py`、`backend/app/core/config.py`

在 v3.0.0（过街等待/台阶/路面/坡度标签、轮椅模式、虚拟桥接）基础上，本轮把坡度数据源从"仅 OSM 标签"扩展为"标签优先 + DEM 高程采样兜底"，并接入高德交通态势作为**明确标注的车行路况代理**。两项均默认开启、可配置关闭，任何失败都显式降级并写入 `quality` / `modelLimitations` / 警告，不影响主流程。

## 1. DEM 坡度采样

- 提供方：`ElevationProvider`（`backend/app/providers/elevation/client.py`），默认调用 Open-Meteo Elevation API（Copernicus DEM GLO-90，免 Key），按 100 点/批查询；坐标按 4 位小数（约 11 m，匹配 DEM 分辨率）取整。
- 缓存：进程内有界 LRU（4096 条）+ 落盘 `backend/data/cache/elevation/elevation_cache.json`（TTL 30 天、最多 5000 条、原子写；损坏/过期条目自动忽略）。失败后 60 秒冷却，避免重复请求。
- 步行网络接入（`build_walking_network(elevation_sampler=...)`）：
  - 仅对**无 `incline` 标签**、非台阶、边长 ≥ `WALKING_DEM_MIN_EDGE_LENGTH_METERS`（默认 20 m）的边采样端点高程；
  - 端点按 5 位小数去重，总采样点数不超过 `WALKING_DEM_MAX_SAMPLE_POINTS`（默认 400，约 4 次请求）；达到上限后其余路段保持平地/标签口径并标记 `demSampleLimitReached`；
  - 坡度 `= |ΔH| / 边长`，阻抗系数 `= 1 + 4 × 坡度`，即阻抗增量 `= 4 × |ΔH|`（等效米）；写入边属性 `slopePercent`、`slopeFactor`、`slopeSource="DEM_SAMPLED"`、`slopeDirection`、`demElevationDeltaMeters`；
  - 坡度超过 35% 视为建筑/树木/桥隧高程噪声，剔除并回退为平地（`demRejectedEdgeCount`）；
  - 任一端无有效高程、响应点数不匹配或请求失败：该边不应用 DEM，警告披露；全部失败时 `demStatus=UNAVAILABLE`、网络质量降为 `DEGRADED`。
- `demStatus` 取值：`SAMPLED` / `PARTIAL` / `UNAVAILABLE` / `SAMPLE_LIMITED` / `NO_ELIGIBLE_EDGE` / `NOT_ENABLED`。`inclineDataStatus` 取值：`OSM_TAG_AND_DEM` / `OSM_TAG_ONLY` / `DEM_SAMPLED` / `NOT_AVAILABLE`。

## 2. 实时路况接入（高德交通态势，车行口径代理）

- 提供方：`AmapProvider.fetch_traffic_snapshot(bbox_gcj02)` 调用 `/v3/traffic/status/rectangle`（`extensions=all`），解析 `trafficinfo.roads` 的名称、状态、方向、速度与折线；高德 `roads[].status` 实际返回数字编码 **1 畅通 / 2 缓行 / 3 拥堵 / 4 严重拥堵**（同时兼容中文文本），归一化为 `SMOOTH` / `SLOW` / `CONGESTED` / `SEVERE_CONGESTION` / `UNKNOWN`；按 bbox 做 300 秒内存 TTL 缓存（最多 16 条）。**高德交通态势仅在部分城市/道路有覆盖**：无覆盖区域返回 `infocode=20003` 时按 `NO_DATA` 快照处理（不抛异常），由步行模型披露未接入。
- 应用层：`MapDataService.fetch_realtime_traffic(bbox_wgs84)` 将 bbox 转 GCJ-02 调高德，再把道路折线转回 WGS-84；任何异常/不支持/无数据都返回 `available=false` 快照并写 `warnings`，不抛出。
- 步行网络接入（`build_walking_network(traffic_snapshot=...)`）：
  - 路况折线投影到米制后，在 `WALKING_REALTIME_TRAFFIC_MATCH_BUFFER_METERS`（默认 30 m）缓冲内匹配步行边，并校验方向（`|cos 夹角| ≥ 0.5`），避免把垂直交叉道路的路况错配到另一条街；
  - 同一步行边匹配多条道路时取最差状态；阻抗乘以系数：畅通 1.0、缓行 1.15、拥堵 1.35、严重拥堵 1.6、未知 1.0；边属性写入 `trafficStatus`、`trafficFactor`、`trafficObservedAt`；
  - 仅对真实步行边匹配（虚拟桥接边不参与）；匹配结果计数写入 `trafficMatchedEdgeCount`、`trafficStatusEdgeCounts`、`trafficFactorMax`、`trafficFactorAppliedEdgeCount`、`trafficObservedAt`；
  - **口径声明**：这是机动车路况代理，不是实时步行人流或人行道拥堵，也不含临时施工封闭；匹配成功时 `realTimeTrafficModeled=true`、`trafficModel="VEHICLE_PROXY"`，并在 `modelLimitations`、警告、`trafficNote` 中逐处注明。
- `trafficDataStatus` 取值：`AVAILABLE`（已匹配并应用）/ `NO_MATCHED_EDGES`（有数据但未匹配到同向步行边，不改变阻抗）/ `NO_DATA` / `UNAVAILABLE`（请求失败或未配置 Key）/ `NOT_ENABLED`（关闭）。
- 关闭方式：`WALKING_REALTIME_TRAFFIC_ENABLED=false`；此时 `realTimeTrafficModeled=false`，`modelLimitations` 写明"实时路况未接入"。

## 3. 配置项

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WALKING_DEM_ENABLED` | true | 是否启用 DEM 坡度采样 |
| `WALKING_DEM_API_URL` | `https://api.open-meteo.com/v1/elevation` | 高程接口地址（可替换为自建/其他兼容服务） |
| `WALKING_DEM_TIMEOUT_SECONDS` | 10 | 单次高程请求超时（秒） |
| `WALKING_DEM_MAX_SAMPLE_POINTS` | 400 | 单次建图最多采样点数 |
| `WALKING_DEM_MIN_EDGE_LENGTH_METERS` | 20 | 短于该长度的边不做 DEM 采样 |
| `WALKING_DEM_CACHE_TTL_SECONDS` / `WALKING_DEM_CACHE_MAX_ENTRIES` / `WALKING_DEM_CACHE_DIR` | 2592000 / 5000 / `backend/data/cache/elevation` | 磁盘缓存 TTL、条目上限与目录 |
| `WALKING_DEM_USE_ENV_PROXY` | false | DEM 请求是否使用系统 `HTTP(S)_PROXY`；默认直连（实测本机代理会导致 open-meteo TLS 握手超时，直连约 1.5 s 返回） |
| `WALKING_REALTIME_TRAFFIC_ENABLED` | true | 是否接入高德交通态势 |
| `WALKING_REALTIME_TRAFFIC_CACHE_TTL_SECONDS` | 300 | 路况快照内存缓存 TTL（秒） |
| `WALKING_REALTIME_TRAFFIC_MATCH_BUFFER_METERS` | 30 | 路况折线与步行边匹配缓冲（米） |

## 4. 输出与披露

- `quality` 新增：`demStatus`、`demSampledEdgeCount`、`demRejectedEdgeCount`、`demUnavailableEdgeCount`、`demEligibleEdgeCount`、`demRequestedPointCount`、`demReturnedPointCount`、`demSampleLimitReached`、`demMinEdgeLengthMeters`、`demMaxSampledPercent`、`demError`、`slopeSourceCounts`；`realTimeTrafficModeled`、`trafficDataStatus`、`trafficSource`、`trafficMethod`、`trafficObservedAt`、`trafficRoadCount`、`trafficMatchedSegmentCount`、`trafficMatchedEdgeCount`、`trafficFactorAppliedEdgeCount`、`trafficStatusEdgeCounts`、`trafficFactorMax`、`trafficMatchBufferMeters`、`trafficModel`、`trafficWarnings`。
- `metrics.walkingAccessibility` 新增：`demStatus`、`demSampledEdgeCount`、`slopeSourceCounts`、`realTimeTrafficModeled`、`trafficDataStatus`、`trafficObservedAt`、`trafficMatchedEdgeCount`、`trafficFactorMax`、`trafficNote`；`modelLimitations` 按本次实际状态动态生成（坡度来源、是否取得 DEM、路况是否接入与代理口径）。
- 前端 `WalkingAccessibility` 类型、`CandidateDetail.vue` / `MetricSummary.vue`、证据/报告/图层文案已同步。
- 地图坡度图层 `walking_slopes`（WGS84 逐边 LineString）：属性含 `slopePercent`、`slopeBucket`（`FLAT <2%` / `GENTLE 2–5%` / `MODERATE 5–8%` / `STEEP ≥8%`）、`slopeSource`、`sourceLabel`、`slopeFactor`、`slopeDirection`、`demElevationDeltaMeters`、`lengthMeters`、`highway`、`steps`、`crossingWaitSeconds`、`trafficStatus`；前端两套画布按分级着色（绿/黄/橙/红），图例显示四档，悬浮路段显示坡度、来源、高差与长度；图层默认可见，最多导出 4000 条边。结果面板「真实步行路网多目标评价」同步显示坡度来源、DEM 采样状态与最大坡度。

## 5. 测试

- `backend/tests/providers/test_elevation_provider.py`（6 项）：批量与内存/磁盘缓存、分批（100 点/批）、失败冷却降级、非法坐标与响应长度不匹配、坐标取整键、默认直连/可配代理。
- `backend/tests/providers/test_amap_traffic.py`（3 项）：高德交通态势解析（数字状态 3→拥堵）与 TTL 缓存、GCJ-02→WGS-84 归一化及失败/不支持降级、20003 无覆盖按 NO_DATA 返回。
- `backend/tests/spatial/test_walking_multiobjective.py`（+4 项）：DEM 坡度估算与 OSM 标签优先、短边/上限/噪声/失败/部分缺失披露、路况因子缩放与方向匹配排除、未启用/未匹配/不可用披露。
- `backend/tests/spatial/test_walking_provider_integration.py`（2 项）：节点装配注入 DEM 采样与路况快照、关闭/失败时的显式降级。
- `backend/tests/spatial/test_walking_slope_layer.py`（3 项）：坡度分级阈值、DEM 采样边导出为 WGS84 线及属性、平地边与无网络时省略图层。
- 全量回归：后端 `632 passed, 1 skipped`、Ruff 通过；前端 typecheck / ESLint / 51 项测试 / build 通过、交互 E2E 32/32。

## 6. 仍然存在的边界

- DEM 为公共高程（约 90 m 量级），是地表高程而非实测步行高程；短边（<20 m）不做采样，超过 35% 的突变视为噪声剔除，桥下/隧道/建筑遮挡处可能不准。
- 实时路况为高德机动车路况，不是步行人流或人行道通行能力；仅按同向 30 m 缓冲匹配，覆盖不到的小路保持无路况因子；快照有 TTL 缓存，非逐秒实时。
- 高德交通态势覆盖有限：实测北京返回 18+ 条道路（状态 1/2 可正常归一化），新乡（含当前位置）返回 `20003` 按 `NO_DATA` 降级；未知状态道路不参与匹配，避免"已建模"假象。
- 实时施工封闭、临时管控、天气、个人步速差异仍未建模；`WALKING_DEM_*` / `WALKING_REALTIME_TRAFFIC_*` 关闭或外部失败时回退到标签/平地与无路况口径并明确披露。
