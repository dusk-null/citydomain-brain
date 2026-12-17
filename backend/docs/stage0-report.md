# 阶段 0 技术与数据可行性验证报告

- 记录时间：2026-12-08（初检）；2026-12-17（复核）
- 操作系统：Windows 11 64 位
- Python 版本：3.14.10（CPython，MSC v.1944，64 bit AMD64）
- 解释器路径：`D:\project\citydomain-brain\backend\.venv\Scripts\python.exe`
- 架构：64 位（sys.maxsize > 2**32 为 True）
- pip 版本：pip 26.3（Python 3.14）

### 2026-12-17 复核补记

- 依赖导入与版本：`pip check` 无冲突；实际锁定见 `requirements-lock.txt`（新增直接依赖 pyrosm 0.29.1，PBF 路网读取已纳入正式 Provider）。
- DeepSeek 最小对话、结构化解析（ParsedRequest）与解释润色均已实测：真实任务中解释润色通过数字证据校验（PASSED_NUMBER_GROUNDING）；固定 55 条请求在线评估结果见 `docs/samples/agent-live-eval.json`。
- GIS 最小算子与 OR-Tools CP-SAT 最小求解脚本（05/06）复跑通过。
- 高德 Web 服务实测中遇到免费 Key 的 `CUQPS_HAS_EXCEEDED_THE_LIMIT（infocode=10021）`：正式实现将顺序请求间隔设为 0.4s（可通过 AMAP_REQUEST_INTERVAL_SECONDS 调整）并对配额类错误做有限退避重试；REAL 任务仍只使用真实数据，失败时明确失败。
- 高德 POI 正式实现使用 `/v3/place/polygon`（矩形检索 + 精确区域裁剪 + 分页上限警告），替代阶段 0 探测中会混入同名异地结果的 `/v3/place/text`。
- 本地 PBF 正式 Provider 已实测：同一区域成功读取道路、水系、bridge/tunnel 标签并完成步行路网连通性诊断（非覆盖口径）；REAL 端到端耗时约 30.7 秒。

## 0-A 依赖与功能验证

| 组 | dry-run | 安装 | 导入 | pip check |
|---|---|---|---|---|
| Agent（langchain / langchain-openai / langgraph） | 通过 | 通过 | 通过 | 通过 |
| GIS 核心（geopandas / shapely / pyproj / numpy / pandas） | 通过 | 通过 | 通过 | 通过 |
| 路网与优化（osmnx / networkx / scipy / ortools） | 通过 | 通过 | 通过 | 通过 |
| Web（fastapi / uvicorn / pydantic / python-dotenv / httpx） | 通过 | 通过 | 通过 | 通过 |
| 测试与质量（pytest / pytest-asyncio / ruff） | 通过 | 通过 | 通过 | 通过 |

功能验证：
- DeepSeek 最小对话：通过
- 结构化输出：通过
- 工具调用：通过
- LangGraph 最小工作流：通过
- GIS 最小算子（点/面、buffer、intersection、area、投影）：通过
- OR-Tools CP-SAT 最小求解：通过

## 0-B 地图数据源

- 高德地理编码、行政区边界、POI 查询：通过
- 高德无效 Key 失败样本：通过
- 本地 PBF 路网：节点 89901，边 101025
- 本地 PBF 道路：17840
- 本地 PBF 水系：250
- 公共 Overpass（overpass-api.de）：不可用，502 / Unrecognized server status，已改用本地 PBF + Pyrosm

## 0-C 坐标正确性

- GCJ-02 ↔ WGS84 单测：8/8 通过
  - 往返误差 < 1 m
  - 偏移量 100–1000 m
  - 无重复偏移
  - 境外坐标不变
- AMap POI 与 OSM 道路叠加：bbox 内 11 个样本，max=27.55 m，mean=10.76 m，容差 50 m，通过
- 发现：高德 place/text 不限定 bbox，同名异地 POI 会混入，阶段 2/3 必须按坐标过滤

## 0-D 路网与环境

- 步行路网：get_network 节点 38579 / 边 43627；to_graph 后节点 10957 / 边 32130
- 连通分量：1，最大分量 10957/10957
- 悬挂节点：1427，约占 13%
- bridge 标签：680（yes 679，boardwalk 1）
- tunnel 标签：192（yes 170，building_passage 19，culvert 3）
- 水系：natural=water 72
- 结论：网络可达性可进入 P0，附条件——阶段 4 必须验证河流两岸无路网连接时不误判连通、桥梁/隧道位置图结构连通、悬挂节点集中区域是否与桥梁缺失相关；不通过则降级为欧氏距离覆盖并明确标注

## 已知限制与风险

- 公共 Overpass 不可用，正式开发使用本地 PBF；阶段 3 的 OSM Provider 按此实现
- get_network 与 to_graph 节点数差异需在阶段 4 固定参数并记录
- 高德 place/text 需按 bbox 过滤
- POI 到最近道路距离不等于坐标转换误差，精确误差以控制点单测为准

## 交付物

- scripts/stage0/ 下 00–10 脚本
- scripts/stage0/gcj02.py
- scripts/stage0/test_coordinate.py
- data/osm/guangdong-261207.osm.pbf（不提交 Git）
- requirements-lock.txt
- 本报告