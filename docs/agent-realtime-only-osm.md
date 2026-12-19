# 完全移除本地 PBF：OSM 全程实时拉取 + 进入页面实时获取当前位置

用户要求：“不要有本地 pbf 了，然后进去后实时拉取一下本地位置”。

## 1. 移除本地 PBF

- 配置文件 `backend/app/core/config.py` 删除 `osm_pbf_path` / `OSM_PBF_PATH`；`.env.example` 中无需该变量。
- 删除本地文件 `backend/data/osm/guangdong-261207.osm.pbf`（约 **168.5 MB**）及空目录 `backend/data/osm/`；仓库不再要求/提供本地 PBF。
- `backend/app/providers/osm/client.py` 的 `OsmProvider` 重写 `__init__/available/_ensure_available/fetch_bundle`：
  - 不再 import pyrosm、不再读取/查询任何本地 `.osm.pbf`；
  - `available()` = `osm_enabled and osm_online_fallback_enabled`；
  - **`fetch_bundle(bbox)` 始终实时拉取**：
    1) 优先 `_fetch_overpass_bundle`（默认 `https://overpass.openstreetmap.fr/api/interpreter`，POST Overpass QL，解析 way highway/water/reservoir/waterway/bridge/tunnel，标注 `retrievalMethod=OSM_OVERPASS_LIVE`，bbox 内存缓存）；
    2) Overpass 失败/空 → 尝试 OSM API 0.6 备用（`retrievalMethod=OSM_API_MAP_FALLBACK`，当前网络通常连接超时）；
    3) 两者都失败/空 → 返回空 ROAD/WATERWAY/BRIDGE_TUNNEL 数据集，由 `MapDataService` 走显式道路缺失 degrade（warning/limitation 明示，未使用 MOCK）。
  - 删除本地 `_safe_ways` / pyrosm 读取逻辑。
  - `fetch_walking_network_stats`：实时模式不构建本地步行路网图，直接返回 `{"available": False, "status": "NOT_AVAILABLE", "warnings": ["实时 OSM 模式未构建本地步行路网图…"]}`；`metrics.networkAccessibility` 仍可用实时 OSM 道路几何计算最短路径。
  - `_dataset` 的默认 `raw_reference` 改为 `OSM 实时数据源`（不再引用 PBF 路径）。
- `/health` 的 `capabilities` 字段由 `osmPbfConfigured` 改为 `osmRealtimeConfigured = osm_enabled and osm_online_fallback_enabled`。
- `.gitignore` 的 PBF 忽略规则可保留（防止误放回本地）；README/实现说明/测试命令更新为“无本地 PBF、实时 OSM”。

## 2. 进入后实时拉取当前位置（已确认）

- 前端进入 `/workspace` 时（地图初始化后）调用 `locateInitialPosition()`：
  - `navigator.geolocation.getCurrentPosition({enableHighAccuracy:true, timeout:10000, maximumAge:0})` **每次进入都取新位置，不用旧缓存**；
  - 同时用 `AMap.Geolocation` 插件（`maximumAge:0`, `noIpLocate:1`）取更精确位置；先到先显示，后到的更高精度（accuracy 更小）覆盖；
  - 成功后地图居中到当前位置 15.3 级并显示蓝色“我的位置 · 约 ±X m”圆点 + 精度圈；无区域/无结果时隐藏空状态引导，直接看到当前位置地图；
  - 定位结果写入共享 `stores/geolocation.ts`，用户说“当前位置/我的位置”时通过 `userLocation` 上送给后端解析（不再默认深圳）；
  - 拒绝授权/超时：保留默认中心并显示空状态引导；用户可允许定位后刷新。
- 本轮用 Playwright 模拟定位 `(lat 35.303, lng 113.926, accuracy 25)` + geolocation 权限进入 `/workspace` 验证：`data-geolocated=true`、`data-user-accuracy=25`、页面出现“我的位置”标签、`.map-empty` 数量=0。

## 3. 验证

- 后端 Ruff 通过；全量 pytest：**313 passed, 1 skipped, 2100 warnings（23.87 s）**；
  - provider 测试更新：删除本地 PBF 缺失测试；集成测试改为可选实时 Overpass 测试（Xinxiang bbox）；
  - 新增实时拉取 provider 单测保留：`OSM_OVERPASS_LIVE` 解析/缓存。
- **真实任务验证（本地 PBF 文件已删除后）**：
  - 位置/新乡 `userLocation=[114.0609675, 35.299038]`，REAL 模式；
  - 新任务 `task_561f01e0236e471b` **COMPLETED**，从对话到结果约 **12.9 秒**；
  - 数据集：`ROAD OSM 39 条 retrievalMethod=OSM_OVERPASS_LIVE`、`WATERWAY OSM 4 条`、`BRIDGE_TUNNEL OSM 2 条`，全部实时；AMAP 药店 2 条 / 需求锚点 6 条；
  - 环境：道路 39 条 / 27.12 km，水系 4 条，桥隧 2 条；
  - 候选 22 个，MCLP OPTIMAL，选中 `cand_018`；结果中无道路/水系缺失 limitation；
  - `/health` 返回 `capabilities.osmRealtimeConfigured=true`（无 `osmPbfConfigured`）。
- 未使用本地 PBF 文件；服务重启后加载新 `OsmProvider`。

## 4. 限制

- 实时 OSM 依赖公共 Overpass 镜像（默认 openstreetmap.fr），公共实例可能限流/延迟/偶发不可用；失败会回退 OSM API（当前网络可能超时）→ 最终显式道路缺失 degrade，不会静默 MOCK；生产建议 `OSM_OVERPASS_API_URL` 指向自建/可信镜像。
- 实时 Overpass 目前只查 way（不解析 relation multipolygon 水面/道路关系），复杂水域可能不完整；AMap 公园/湖泊 POI 250m 近似排除仅在 OSM 水系完全缺失时作为最后防线。
- 步行路网连通性诊断（pyrosm）已停用；`metrics.networkAccessibility` 道路最短路径仍使用实时 OSM 道路几何。
- 首屏定位依赖浏览器/系统位置服务权限；桌面 WiFi/IP 定位精度可能几十米到数公里，页面会显示 accuracy 和精度圈。
