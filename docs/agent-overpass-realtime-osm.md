# 实时拉取 OSM：Overpass API 兜底（不再只依赖广东本地 PBF）

> 阶段 33 更新：此后已**完全移除本地 PBF**（删除 `guangdong-261207.osm.pbf`/`OSM_PBF_PATH`；`fetch_bundle` 始终实时 Overpass，步行网络诊断改 NOT_AVAILABLE）。最新说明见 [agent-realtime-only-osm.md](agent-realtime-only-osm.md)；下文保留为实现过程记录（“本地 PBF 优先”已不再适用）。

用户问：“你不能实时拉取吗 非要本地 OSM 吗”。结论：**现在可以实时拉取真实 OSM 道路/水系/桥隧数据**；本地 PBF 只是速度优先的缓存，不是唯一来源。

## 之前的限制

- `OsmProvider.fetch_bundle` 已有“本地 PBF 无该区域 → OSM API 0.6 在线兜底”（`_fetch_online_bundle`），但当前网络访问 `api.openstreetmap.org` 多次 `ConnectTimeout`；
- `osm_online_fallback_enabled` 默认 true，但每次先读完 `guangdong-261207.osm.pbf`（无河南要素）再等 OSM API 重试；失败后走显式道路缺失 degrade；
- 因此新乡任务虽然有真实 AMap 药店/POI，却一直拿不到真实 OSM 道路/水系。

## 方案选择（实测）

| 来源 | 实测 |
|---|---|
| `api.openstreetmap.org/api/0.6/map` | ConnectTimeout（多轮） |
| `https://overpass-api.de/api/interpreter` | 超时/不可用 |
| `https://overpass.private.coffee/api/interpreter` | HTTP 200 但运行时错误（OSM3S 数据库 socket 不存在） |
| `https://overpass.osm.ch/api/interpreter` | 可访问、JSON 正常，但仅瑞士数据，对新乡返回 0 道路 |
| **`https://overpass.openstreetmap.fr/api/interpreter`** | **可访问、JSON 正常，新乡 bbox 2.77 秒返回 40 条道路 / 4 条水系 / 2 条桥隧** |

选 openstreetmap.fr 的公开 Overpass 实例作为默认实时源；可通过 `OSM_OVERPASS_API_URL` 换成自建 Overpass/其他镜像。Overpass 是公共共享服务，有速率限制，生产建议配置自己的实例/配额。

## 实现

- `backend/app/core/config.py` 新增：
  - `osm_overpass_enabled: bool = True`
  - `osm_overpass_api_url: str = "https://overpass.openstreetmap.fr/api/interpreter"`
  - `osm_overpass_timeout_seconds: float = 25.0`
  - `osm_overpass_max_attempts: int = 2`
- `backend/app/providers/osm/client.py` 新增 `_fetch_overpass_bundle(bbox)`：
  - 用 POST 发送 Overpass QL（`[out:json][timeout:N]; way["highway"](bbox); way["natural"="water"]... way["landuse"="reservoir"]... way["waterway"]... way["bridge"]... way["tunnel"]...; out geom;`）；
  - 解析 `elements` 的 way geometry：
    - highway → ROAD LineString（name/highway/oneway/lanes）；
    - natural=water / landuse=reservoir → WATERWAY Polygon（未闭合则 LineString）；waterway=stream/river 等 → LineString；属性带 `kind=water_area|waterway`；
    - bridge/tunnel 标签 → BRIDGE_TUNNEL（kind=bridge/tunnel）；
  - 复用 `UnifiedDataset`/`_dataset`，provider=OSM、dataMode=REAL、license=ODbL attribution、`meta.retrievalMethod = "OSM_OVERPASS_LIVE"`、`raw_reference` 注明 Overpass 实时 URL/bbox；
  - 结果按 bbox 写入进程内 `_online_cache`（同 bbox 不重复请求；仅内存，不落盘）；
  - bbox 面积超限（沿用 `osm_online_max_bbox_area_degrees`，默认 0.2 平方度）显式 `DATA_PROVIDER_ERROR`；
  - 网络/HTTP/JSON 失败按 `osm_overpass_max_attempts` 重试。
- `fetch_bundle` 顺序：
  1. 先读本地 PBF（快；广东范围任务无需在线）；
  2. 若本地 roads=0 且 `osm_online_fallback_enabled=true`：**优先 Overpass 实时源**；成功直接返回（不再读空水系、不再等 OSM API）；
  3. Overpass 失败/空：仍尝试原 OSM API 0.6 XML 兜底；
  4. 两者都失败：保持上一轮显式道路缺失 degrade（明确 warning/limitation、不切 MOCK），不是硬失败。
- 有了真实 OSM 水系后，候选点水体排除直接使用真实 `waterways` 几何（原有的 `waterExclusionBufferMeters=30m`），不再需要高德公园 POI 250m 近似兜底；后者仍作为无任何水系数据时的最后防线。
- 道路数据集恢复后，路网连通性诊断/`metrics.networkAccessibility` 可重新工作（步行网络诊断目前仍读本地 PBF，对非广东会标记不可用，不阻断；网络可达性用实时 OSM 道路几何计算）。

## 验证

- 新增 `tests/providers/test_osm_amap_real_fallbacks.py::test_overpass_realtime_fallback_parses_roads_waterways_bridges_and_caches`：
  - 模拟 Overpass JSON：3 条道路（含 bridge/tunnel 的 highway）、2 条水系（Polygon 水面 + LineString 河道）、2 条桥隧；
  - 断言 `retrievalMethod=OSM_OVERPASS_LIVE`、ODbL attribution、URL/timeout、query 含 `way["highway"]`/`out geom`、同 bbox 二次调用走缓存。
- 后端全量：**313 passed, 1 skipped, 2100 warnings（23.56 s）**，Ruff 通过。
- 真实新乡复验（同一 `userLocation=[114.0609675, 35.299038]`，REAL）：
  - 任务 **`task_a15d77662fc04f1b` COMPLETED**，从 `/agent/chat` 到结果约 **17.4 s**；
  - 数据模式 `effectiveDataMode=REAL`；
  - 数据集：`ROAD OSM 39 条 GOOD retrievalMethod=OSM_OVERPASS_LIVE`、`WATERWAY OSM 4 条 GOOD`、`BRIDGE_TUNNEL OSM 2 条 GOOD`、AMAP 药店 2 条 / 需求锚点 6 条；
  - 环境：`roadFeatureCount=39`、`roadLengthKilometers=27.1241`、`waterFeatureCount=4`、`bridgeCount=2`；
  - 候选 **22 个**（上限 24），MCLP **OPTIMAL**，选中 `cand_018` 坐标 `[114.0611881, 35.304706]`，位于真实 OSM 水系/公园排除之后；
  - 结果中**不再有**道路/水系缺失 warning 或 limitation。
- 前端本轮无改动（仍只在地图显示 MCLP 选中候选 + 真实药店；上一轮已验证）。

## 限制与说明

- Overpass 为实时 OSM 数据，可能比本地 PBF 更新，也可能在公共镜像繁忙时限流/失败；失败会自动退到 OSM API 再退到显式道路缺失 degrade，不会静默 MOCK。
- 默认镜像仅用于开发/演示；生产建议 `OSM_OVERPASS_API_URL` 配置自建/可信 Overpass 实例，并遵守 ODbL 署名与公共实例使用政策。
- 实时 Overpass 只查询 way 类型（不解析 relation multipolygon 水面），水面关系型大湖可能不完整；后续可加 relation 解析或用本地河南 PBF。
- 若只想完全离线：设置 `OSM_OVERPASS_ENABLED=false`/`OSM_ONLINE_FALLBACK_ENABLED=false`，使用本地 PBF（需提供覆盖目标区域的 PBF）。
