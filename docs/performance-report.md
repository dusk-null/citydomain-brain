# 性能基准报告

- 日期：2026-12-17
- 机器/环境：Windows 11 x64、Python 3.14.10、Node 24.15.0（未记录 CPU/RAM 具体型号，因此数据只用于同一环境回归对比，不构成 SLA）。
- 原则：先测量再设定目标；本报告只给出本次实测值，不虚构固定耗时承诺。

## 1. 合成区域基准（纯空间引擎，确定性）

脚本：`backend/scripts/benchmark.py`；结果原始数据：`docs/samples/benchmark-results.json`。

口径：矩形区域，药店随机均匀分布密度约 2 家/km²（固定 seed=42），服务半径 500 m，`k=3`，需求代理使用均匀网格（最大 1800 点，起始 250 m），无道路数据（故 `roadAccessibility` 维度不可用并被剔除重新归一化）；每次测量含覆盖分析、需求网格、候选生成/评分、MCLP（CP-SAT 1 worker、时间上限 5s）。内存为 `tracemalloc` 峰值（Python 分配追踪，不是进程 RSS）。

| 样本 | 面积 (km²) | 药店数 | 需求代理点 | 候选点 | 覆盖分析 (ms) | 需求网格 (ms) | 候选生成+评分 (ms) | MCLP 求解 (ms) | MCLP 状态 | 求解器内部耗时 (ms) | 总核心测量 (ms) | tracemalloc 峰值 (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| small | 4.014 | 8 | 64 | 80 | 1.47 | 2.44 | 26.39 | 789.05 | OPTIMAL，目标 15.0，选 3 | 5.96 | 823.40 | 33.21 |
| medium | 64.221 | 128 | 1030 | 76 | 13.04 | 30.93 | 34.41 | 1252.51 | OPTIMAL，目标 37.0，选 3 | 1242.67 | 1389.18 | 5.62* |
| large | 256.884 | 514 | 1733 | 66 | 57.80 | 51.08 | 94.19 | 10.26 | OPTIMAL，目标 17.0，选 3 | 2.72 | 408.74 | 34.79 |

\* tracemalloc 峰值受 Python GC 回收时机影响，medium 的追踪峰值低于 small/large 不代表其进程实际内存更小；未测完整进程 RSS（MVP 未引入 psutil 等额外依赖）。所有测量含候选覆盖矩阵与输入准备（总核心测量 > 各阶段之和的差值即矩阵构建等杂项）。

观察：
- 覆盖分析（缓冲区并集/求交）在 514 家药店、256 km² 下约 58 ms；候选生成+评分约 94 ms；需求网格约 51 ms。
- CP-SAT MCLP 耗时依赖实例结构（覆盖集合重叠度/对称性），在小/中样本上为数百毫秒至约 1.3 s；大样本因可行空间结构不同仅约 10 ms；不能据规模单独推断求解时间。求解器内设 `max_time_in_seconds=5`，超时会返回明确状态而非无限等待。
- 最大候选数硬上限 80、需求点上限约 1800，保证浏览器与求解时间可控；形状简单时可不足 80。

## 2. 真实数据任务实测（REAL，含外部网络与本地 PBF/LLM）

任务 `task_4ce7ce958d8d4025`：地址缓冲区 3000 m（28.26 km²），高德药店 POI 152 家（AMap 分页限速 0.4s/请求），需求锚点 100 条（4 页上限截断），OSM 道路 5665/水系 78/桥梁隧道标签 640，步行路网 9017 节点 13201 边；`serviceThresholdMeters=500`，`newFacilityCount=3`，候选 80，需求代理点 448。

| 阶段（前端任务状态轮询，1s 采样，时间含阶段间过渡与外部请求） | 到达时刻约 (s) | 备注 |
|---|---:|---|
| task_started / PARSING_INTENT → ACQUIRING_DATA | 0.0 → 1.1 | DeepSeek 结构化解析（~1–2 s） |
| ACQUIRING_DATA → NORMALIZING_DATA | 1.1 → 25.6 | 高德药店+锚点分页（AMap 限速+退避）+ OSM PBF 提取 + 步行路网诊断 |
| NORMALIZING_DATA → DETECTING_ENVIRONMENT | 25.6 → 26.6 | 坐标纠偏/过滤/去重/裁剪 |
| DETECTING_ENVIRONMENT → GENERATING_CANDIDATES | 26.6 → 27.7 | 环境摘要 |
| GENERATING_CANDIDATES → OPTIMIZING | 27.7 → 28.7 | 需求代理网格+候选生成/评分 |
| OPTIMIZING → GENERATING_EXPLANATION | 28.7 → 29.7 | MCLP 求解器内部耗时 1104.185 ms（OPTIMAL，80 候选×448 需求） |
| GENERATING_EXPLANATION → COMPLETED | 29.7 → 30.7 | 证据模板 + DeepSeek 润色（数字校验通过） |
| **总耗时** | **约 30.7 s** | 其中数据获取占绝大部分；不是 SLA 承诺 |

- What-if 还额外求解 1、2、3 家的方案（本次 3 家复用主解），均 OPTIMAL；求解总时间包含在任务耗时内。
- MOCK 浏览器 E2E 同规模区域（24.12 km²）任务约 2 秒左右（来自界面“耗时约 1.99 s”记录，含 DeepSeek 解析/润色、纯本地模拟数据、无外部 IO）；仅用于演示体验参考。
- 首次真实请求曾因高德免费 Key QPS 并发限制失败（10021）；加限速/退避后成功。若外部 Provider 持续超时，REAL 任务会在获取阶段失败并披露，不会静默降级。

## 3. 复现与备注

```powershell
cd backend
.\.venv\Scripts\python.exe scripts\benchmark.py      # 约 6 秒内，写 docs/samples/benchmark-results.json
# 真实任务性能依赖外部网络、Key 配额、PBF 快照；本次真实任务快照见 docs/samples/real-analysis-snapshot.json
```

- 基准脚本不调用外部网络/LLM，结果可复现（确定性 seed）；但不同机器/CPU、Python 小版本、依赖版本可能影响绝对耗时。
- 未做浏览器端渲染 FPS/内存基准；真实任务 5665 条道路/5724 path 在 headless Chrome 可交互加载成功（见 E2E 记录），但大数据量下可进一步用 Canvas/WebGL 或矢量瓦片优化。
- 结论：在本机与当前 MVP 规模下，确定性核心计算远低于外部数据获取耗时；主要瓶颈是外部 Provider 延迟/限速与 OSM PBF 读取；设置分页上限/候选上限/求解时间限制避免无界增长。
