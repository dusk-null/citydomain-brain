# 真实五源全链路任务验证记录

日期：2026-12-26  
环境：本地 `127.0.0.1:8000`（uvicorn，`APP_ENV=development`、`DATA_MODE=REAL`），`backend/.env` 中 DeepSeek、高德 Web Service Key 已配置且不在本文输出  
结论：**真实五源（DeepSeek + 高德 POI/地理编码/实时路况 + OSM Overpass + Open-Meteo DEM）在同一次任务中全部实际参与并产出结果；任务 COMPLETED，导出 md/docx/pdf/json 全部可用。**

## 1. 验证链路

| 步骤 | 调用 | 结果 |
|---|---|---|
| 1 | `POST /api/v1/agent/chat`（session `livechain-20261226b`，消息“在深圳大学附近 800 米内分析药店覆盖，推荐 2 家”） | `parseSource=LLM`（DeepSeek），高德地理编码成功，生成 `region_d24824e8071a`（ADDRESS_BUFFER，800 m，约 2.01 km²），`canConfirm=true`，签发确认凭据 |
| 2 | `POST /api/v1/agent/chat`（`confirm=true`，`confirmationToken`，`dataMode=REAL`） | 创建任务 `task_59e9e0a606a342bf`，`requestedDataMode=REAL` |
| 3 | `GET /api/v1/tasks/task_59e9e0a606a342bf` 轮询 | `RUNNING → COMPLETED`；`effectiveDataMode=REAL`，`fallback=null` |
| 4 | 结果 / 图层 / 事件 / 审计 / 导出接口 | 全部 200；见下文证据 |

任务耗时：创建于 `2026-12-26T13:44:55.879679Z`，结果生成于 `2026-12-26T13:46:22.278281Z`（约 86 s，含高德 POI/需求锚点、OSM Overpass、DEM 批量采样、高德实时路况与步行多目标 CP-SAT）。

补充：验证前用“深圳市南山区科技园附近 800 米”发起时，高德地理编码返回 `ENGINE_RESPONSE_DATA_ERROR（infocode=30001）`；系统正确返回 `needsRegion=true` 与 Skill 失败警告，没有编造区域或静默降级。换成“深圳大学附近 800 米”后全链路成功。

## 2. 五源实际参与证据

| 数据源 | 本次实际调用与产出 | 结果字段证据 |
|---|---|---|
| **DeepSeek** | 对话意图解析、任务解释生成、任务内节点级 LLM 编排 | 任务审计：`llm_parse`（model `deepseek-chat`）、`llm_explanation`（model `deepseek-chat`）；`taskPlan.orchestration.mode=LLM_ORCHESTRATED`，11 条决策中 2 条为 LLM 决策（`orchestrate_plan`、`normalize_spatial_data`），其余 9 条为唯一后继上的确定性决策 |
| **高德 POI** | 药店 POI 与居住类需求锚点 POI（GCJ-02 → WGS84，按区域精确裁剪） | 数据集：`PHARMACY_POI` 6 条（原始 9 条，区域外移除 3 条）、`DEMAND_ANCHOR_POI` 93 条；`provider=AMAP`，`sourceCrs=GCJ02` |
| **OSM Overpass** | 道路、水系、桥梁/隧道、步行障碍与过街节点；据此构建步行路网 | 数据集：`ROAD` 551、`WATERWAY` 2、`BRIDGE_TUNNEL` 40、`WALKING_BARRIER` 14、`WALKING_CROSSING` 122，来源 `EPSG:4326`；步行网络 `nodeCount=2369`、`edgeCount=2737` |
| **Open-Meteo DEM** | 对长度 ≥20 m 的步行边批量采样端点高程，估算坡度 | `demStatus=PARTIAL`，`demSampledEdgeCount=272`；`slopeSourceCounts={FLAT:2454, DEM_SAMPLED:272, VIRTUAL_GAP_BRIDGE:11}`；2 条坡度 >35% 的路段按噪声剔除回退平地 |
| **高德实时路况** | 取区域路况矩形快照，按 30 m 缓冲与方向一致性匹配到步行边 | `trafficDataStatus=AVAILABLE`，`realTimeTrafficModeled=true`，`trafficMatchedEdgeCount=1009`，`trafficFactorMax=1.35`，快照时间 `2026-12-26T13:46:11.789247Z`（任务执行当时实时拉取） |

> 说明：DEM 与实时路况经 Provider 在步行模型内部直接消费，不作为独立 GeoJSON 数据集出现在 `dataQuality.datasets`，而是记录在 `metrics.walkingAccessibility` 的 `demStatus / trafficDataStatus / slopeSourceCounts / modelLimitations` 中。

## 3. 业务结果摘要

- 区域：深圳大学附近 800 米（约 2.01 km²）；识别 6 家药店；800 m 服务半径下欧氏面积覆盖率 93.4%。
- 需求代理（真实高德居住类 POI 密度代理，非人口数据）覆盖率 91.0%。
- 真实 OSM 步行路网主模型：基线覆盖率 59.9% → 选 2 家后 97.7%；平均路网出行距离由约 1000 m 降至 740.8 m（改善约 259.4 m）；`networkImprovement=0.32622`。
- 主优化 `OPTIMAL`（Google OR-Tools CP-SAT），选中 `cand_005`、`cand_006`。
- 独立标准模型同一阻抗矩阵求解：`P_MEDIAN_CP_SAT` `OPTIMAL`（目标 10639.18，selected 2，252 ms）；`P_CENTER_CP_SAT` `OPTIMAL`（目标 1006.02，selected 2，8.7 ms）。
- 图质量：`walkingAccessibility.status=DEGRADED`（已披露原因：11 条 ≤80 m 虚拟桥接、2 条 DEM 坡度超阈值剔除、2 条线性障碍相交边被排除），`networkStats` 为单连通分量 2369 节点（即诊断用图）；两者口径不同，均在结果中披露。

## 4. 图层、事件、审计与导出

- 图层 10 个：`region`、`facilities`(6)、`roads`(551)、`waterways`(2)、`bridges`(40)、`coverage`、`uncovered_areas`、`walking_slopes`(2726)、`candidates`(24)、`candidate_service_areas`(2)。
- SSE 事件类型（去重后 15 种）：`task_started`、`parameter_resolution_completed`、`task_plan_created`、`region_resolved`、`data_acquisition_started`、`data_acquisition_completed`、`spatial_data_normalized`、`environment_detected`、`algorithm_selected`、`coverage_analysis_completed`、`candidates_generated`、`optimization_completed`、`task_plan_revised`、`layer_ready`、`task_completed`。
- 任务审计 8 条：`llm_parse`、`skill_call`（区域数据/归一化/环境/覆盖/解释）、`llm_explanation`、`deterministic_validation`。
- 导出全部 200 且是真实文件：
  - `format=md`：`text/markdown`，约 34.3 KB
  - `format=docx`：`application/vnd.openxmlformats-officedocument.wordprocessingml.document`，约 43.9 KB
  - `format=pdf`：`application/pdf`，约 27.1 KB
  - `format=json`：`application/json`，约 395 KB
- 会话历史 `GET /agent/sessions/livechain-20261226b/history` 返回 2 条消息与 `latestTurnAudit`（含 `taskCreated`）。

## 5. 步行阻抗参数口径与“实测校准”边界

本次验证确认：**所有经验系数都已在结果中逐项披露**（`walkingAccessibility.modelLimitations`、`dataQuality`、`walking_slopes` 图层属性与导出报告），没有任何未经声明的隐性假设。当前参数如下（代码位置 `app/spatial/accessibility/walking_model.py`）：

| 参数 | 当前取值 | 依据/性质 |
|---|---|---|
| 基准步速 | 1.25 m/s（4.5 km/h） | 通用步行速度假设 |
| 台阶系数 | ×2.2 | 经验值 |
| 路面系数 | 铺装 1.0；碎石/土路 1.15–1.25；鹅卵石 1.35；沙/泥 1.6 | 经验值 |
| 坡度系数 | 阻抗 ×（1 + 4 × \|坡度\|），10% → 1.40 | 经验线性模型；坡度来源优先 OSM `incline`，否则 DEM 端点高差（公共 DEM，非实测高程） |
| 过街等待 | 信号灯 20 s / 无控制 6 s / 斑马线 4–5 s / 未知 8 s，按 1.25 m/s 折算等效米 | 保守固定假设，非实时信号配时 |
| 实时路况系数 | 畅通 1.0 / 缓行 1.15 / 拥堵 1.35 / 严重拥堵 1.6 | 高德**车行**交通态势代理，非步行人流 |
| 虚拟桥接 | ≤80 m 最小几何间隙（本次最大 44.9 m，共 11 条） | 仅修补拓扑断裂，非真实道路 |
| 轮椅模式 | 排除 `wheelchair=no` 与无坡道台阶 | 仅标签可用时生效 |

**未做“实测校准”的原因**：校准需要真实观测数据（例如带 GPS 的步行轨迹、实测过街等待时长、分路段实测步行耗时）。当前仓库与公开数据中没有这类标注集；在没有测量数据的情况下改动系数只是换一组拍脑袋的数字，不能称为“校准”。因此本次：
- 不伪造实测数据，不把经验参数宣传为实测步行时间；
- 已验证这些参数在接口、图层、报告与 `modelLimitations` 中均可追溯；
- 后续若拿到 GPS 轨迹/现场计时样本，可基于 `walking_impedance.py` 的系数常量做离线拟合，并在策略配置中记录校准版本与样本来源（可作为下一步独立工作项）。

## 6. 遗留边界（仍成立）

1. 本次只验证了单次真实全链路；未做真实外部服务超时/限流/配额耗尽的受控演练与高并发压测。
2. `步行网络` 数据来自 OSM 志愿者，道路/障碍/过街标签缺失会影响连通性（本次已出现 2 条线性障碍相交边被排除、11 条虚拟桥接）。
3. 需求侧为高德居住类 POI 密度代理，不是人口栅格数据。
4. 仓库仍无 Dockerfile/Compose；`API_AUTH_ENABLED=false`、`APP_ENV=development`，公网部署前需补齐。
5. 本次验证任务 `task_59e9e0a606a342bf` 保留了 SQLite 记录、导出文件与会话历史，未清理。
