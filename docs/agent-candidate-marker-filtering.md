# 修复：候选点标到湖里 / 地图标记过多，改为合理标注

## 问题原因

用户新乡 REAL 任务 `task_22e791d6de7b4bf0`（区域“我的位置附近 1000 米”）反馈“湖里还标，标的也太多”：

- 任务里 `candidates` 图层有 **72 个候选点**（`maxCandidates` 默认 80，自适应网格为凑满 80 个生成了 72 个），前端地图把 72 个橙色未入选候选点 + 绿色选中点全部画出来，视觉上非常多；
- 该任务 OSM 本地 PBF 不覆盖河南且在线 OSM 不可用 → `waterways` 数据集为 0 条；候选点生成时原本依赖 OSM 水系 `water_metric` 做水体排除，缺失时没有排除，**平原湖公园/湖面附近的网格候选点（cand_013/015/014 等）被标在湖里/公园里**；
- MCLP 选中的 `cand_028` 坐标约 `[114.0599931, 35.302373]`，也落在经开区平原湖公园水域范围（截图确认）。所以只隐藏未入选点还不够，必须对水域风险做兜底约束。

## 修复

### 1. 地图只合理标注推荐点（前端）

- `AMapMapCanvas.vue` / `VectorMapCanvas.vue` 的候选点渲染：
  - 默认只渲染 `selectedByOptimization=true` 的 MCLP 推荐候选（绿色带编号圆点）+ 现有药店 POI（红色）；
  - 未入选候选不再默认画到地图上；右侧「候选点」列表仍保留全部候选，**点击某行**时该候选临时以橙色点/高亮显示（`selectedCandidateId`）；
  - 图例中“未入选候选”文案改为“右侧列表查看/点击高亮”。
- `LayerControl.vue` 增加说明：`地图仅标出 MCLP 推荐选中点；其余候选在右侧「候选点」列表查看（点击某行会临时高亮）`（绿色小提示）。
- 这样地图默认只显示 1 个绿色推荐点 + 2 个真实药店 POI（本案），不再是 72 个橙色点。

### 2. 候选数量合理化（后端）

- `backend/app/applications/pharmacy/config.json`：`internal.maxCandidates` **80 → 24**；小区域（1km 圆 3.14 km²）会生成约 20~24 个候选而不是 72 个，右侧候选列表更适中；What-if/优化仍有足够候选。

### 3. OSM 水系缺失时用高德公园/湖面 POI 做保守水域排除（后端）

- `agent/graph/nodes.py` 新增 `_amap_water_exclusion_metric(ws, epsg, radius_meters)`：
  - 仅在 `effective_data_mode == REAL` 且 OSM `waterways` 为空时触发；
  - 在当前分析区域 GCJ bbox 内查询高德 POI 关键词：`公园`、`湖泊`、`水库`、`湿地`（`max_pages=1`）；
  - 将 POI GCJ-02 坐标转 WGS84 → 投影到米制 → 每个 POI 生成 `waterPoiFallbackRadiusMeters=250m` 缓冲圆；union 后作为候选点生成器的 `water_metric` 近似排除（生成器还会叠加原有 `waterExclusionBufferMeters=30m`）；
  - 兜底查询失败/无结果时不失败，但会显式 warning“未执行水体排除，须实地核查”。
- `config.json` 新增 `internal.waterPoiFallbackRadiusMeters: 250.0`。
- 结果限制说明：若使用了高德 POI 兜底，明确披露“用高德公园/湖泊/水库/湿地 POI 的 250 米缓冲带近似排除明显公园/湖面；不等同真实水体边界，河道/小水体仍可能未覆盖，推荐点必须实地踏勘”；若未应用兜底则披露“未执行水体排除”。
- 注意：这是**近似避让**（用于避免明显湖面/公园里推荐候选），不是精确水体多边形；OSM 水系/道路恢复或提供河南本地 PBF 时仍按真实水系做精确排除。

## 验证

- 后端全量：**312 passed, 1 skipped, 2100 warnings（23.35 s）**，Ruff 通过。
- 前端：typecheck / lint / build 通过；JS **1,439.86 kB / gzip 491.12 kB**，CSS 60.33 kB / gzip 11.17 kB。
- 真实复验（同一新乡位置 `userLocation=[114.0609675, 35.299038]`、REAL 模式）：
  - 新任务 `task_a635463615bf41d8` **COMPLETED**（约 31s，含本地 PBF 读取 + 在线 OSM 连接失败后的降级）；
  - 候选数 **20**（原 72），MCLP `OPTIMAL`，选中 **cand_010**，坐标 `[114.0637559, 35.3027223]`，位于区域东侧，不在平原湖公园/湖面；原 cand_028 等湖面候选被排除；
  - 结果 warning 明确：`OSM 水系数据缺失：已用高德「公园/湖泊/水库/湿地」POI 的 250 米缓冲带作为候选点水体排除近似…`；
  - 地图 UI 验证：新任务页 `.cdb-amap-candidate` 总数=1、`.picked`=1、`.cdb-amap-facility`=2；图层控制提示可见；截图 `docs/screenshots/00-candidate-markers-fixed.png` 可见唯一绿色推荐点在湖/公园东侧陆地区域，不再是满屏橙点/湖中推荐。
- 旧任务 `task_22e...` 重新打开仍会因历史数据中选的 cand_028 在湖区而显示旧推荐点（历史结果不重算）；重新发起一次分析即可得到新过滤后的结果。

## 涉及文件

- `backend/app/agent/graph/nodes.py`
- `backend/app/applications/pharmacy/config.json`
- `frontend/src/components/map/AMapMapCanvas.vue`
- `frontend/src/components/map/VectorMapCanvas.vue`
- `frontend/src/components/map/LayerControl.vue`
- `docs/screenshots/00-candidate-markers-fixed.png`
- 文档计数/摘要：README、test-report、development-report、final-report
