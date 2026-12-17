# 演示脚本（约 5–8 分钟）

> 推荐环境：后端已启动（`backend` 目录：`.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`），前端已启动（`frontend` 目录：`npm run dev`），浏览器打开 `http://127.0.0.1:5173/workspace`。后端 `.env` 配置了 DeepSeek 与高德 Web 服务 Key 且本地 PBF 存在时可演示 REAL；否则选择 **MOCK** 演示完整流程（所有位置、事件、结果都会明确标注 MOCK）。

## 0. 界面与原则（1 分钟）

- 顶部：城域智脑 CityDomain Brain、示范场景 药店 PHARMACY、MVP 单 Worker·内存存储、后端在线状态。
- 三栏：左侧区域输入/AI 对话/任务过程/澄清；中间地图与图层；右侧摘要/候选点/方案对比/数据与口径。
- 强调：Agent 只理解与编排；覆盖率、评分、优化解由后端确定性 GIS/CP-SAT 计算；结果始终带数据来源、口径、质量与限制。

## 1. 选择分析区域（1 分钟，任选其一）

1. **行政区**：默认填写“南山区 / 深圳市 / 区县”→ 点击「解析行政区边界」。说明同名行政区会按城市消歧、GCJ-02 专用纠偏到 WGS84（界面聊天区显示转换链）。
2. **地址 + 半径**：切到「地址+半径」，填写“深圳大学 / 深圳市 / 3000”→ 「解析地址缓冲区」。说明先地理编码再转 WGS84、在 UTM 米制投影下 buffer，输出 Polygon；不是道路可达范围。
3. **地图绘制**（高德 JS API 2.0 底图；无 Key/加载失败自动回退内置矢量地图）：切到「地图绘制」→ 点「矩形绘制」→ 可先点地图右下角缩小按钮扩大视野（高德底图初始 zoom 14.5）→ 在高德底图上按住拖拽（建议拖出约 20–40 km²；太小且被模拟药店完全覆盖时会没有候选缺口）→ 释放即提交。或「多边形」逐点单击，**双击结束**（至少 3 点）；Esc/取消。高德 MouseTool 输出 GCJ-02，前端显式以 `coordinateSystem:"GCJ02"` 提交后端专用纠偏为内部 WGS84；若回退到内置 WGS84 矢量画布，则矩形/多边形由「完成绘制（Enter）」/点回首点闭合，显式提交 `coordinateSystem:"WGS84"`。两种引擎最终都由后端标准化为闭合 Polygon。高德底图需在高德控制台配置 JS API Key 域名白名单；备用矢量地图无在线底图、离线可用。

## 2. 发起分析（1–2 分钟）

- 左侧第 2 步「描述分析需求」：默认可直接用提示词“分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米”。可点快捷标签：
  - 「推荐 3 家药店」；
  - 「只分析现状（触发澄清）」：用于演示缺少数量的澄清恢复；
  - 「What-if 1 / 2 / 3 家」：比较不同新增数量方案；
  - 「阈值 1.2 公里」：演示单位换算。
- 数据模式下拉：
  - **MOCK**：离线演示完整流程；会调用 LLM（若已配置）做解析/润色，但空间数据全为程序生成并标 MOCK。
  - **REAL**：真实高德 POI + OSM PBF + 路网诊断；无 Key/失败时任务明确失败，不会静默改模拟数据。
  - **AUTO**：默认也先尝试真实；仅当 `ALLOW_AUTO_MOCK_FALLBACK=true` 时整批降级 MOCK 并全链路披露。
- 「显式参数（可选覆盖）」：可填新增数量/服务半径，来源为 USER_EXPLICIT，优先于提示词解析值与行业默认值；非法显式值会被 422 拒绝，不静默回退默认。
- 点「开始分析」→ 自动进入 `/tasks/:taskId`。左侧任务卡片展示阶段与事件（不显示伪造百分比）、SSE 重连提示、取消按钮。

## 3. 观察过程与结果（2 分钟）

- 任务运行：观察事件标签（任务开始→参数治理→数据获取→空间标准化→环境感知→算法选择→覆盖分析→候选生成→组合优化→图层就绪→任务完成）。可展开全部事件。
- 地图默认图层：分析区域边界（深色）、现有覆盖区（蓝色半透明）、未覆盖/薄弱区（橙色斜线）、现有药店 POI（红点）、候选点（橙色未入选小点；**绿色带数字为 MCLP 选中**；数字为选中集合内标记序号，不代表优先级）。悬停 POI/候选点看 tooltip；点击候选点高亮并在右栏展示详情。
- 右上「图层控制」：按需勾选 `道路`、`水系`、`桥梁/隧道`、`需求代理网格（非人口）`、`候选点服务范围`；图层几何由独立 GeoJSON 接口懒加载；MOCK 任务右上角及图层控制有 MOCK 提示。
- 右侧：
  - **摘要**：面积覆盖率（分子/分母/半径/方法）、未覆盖面积、药店数、需求代理基线、MCLP 推荐数量/状态、模型推算新增后代理覆盖率；参数来源标签（用户显式/需求解析值/行业默认）；AI 解读徽标（DeepSeek 润色且数字校验通过，或确定性模板）。
  - 滚动看 Top10 候选评分条形图（绿色=MCLP 选中）与环境摘要（道路长度/密度、水系、桥隧标签、路网诊断；网络覆盖未启用说明）。
  - **候选点**：顶部说明 `selectionMethod` 与优化状态；列表左序号是单点评分名次，绿色徽标是 MCLP 选中；点任一行查看评分分项（原始值/归一化/原始权重/实际权重/贡献、不可用维度）、理由、限制、坐标与覆盖增益。强调单点评分≠组合最优、候选点≠可建设地块。
  - **方案对比**：基线 + 新增 1/2/3 家卡片（状态/选中候选/需求代理覆盖率前后/提升/新增权重/耗时/gap）与 ECharts 对比图；说明同一快照/网格/候选/半径，比较的是代理需求权重口径而非面积或人口，不是未来收益保证。
  - **数据与口径**：数据模式披露、数据质量警告、每个数据集 provider/源坐标→内部坐标/转换链/许可与署名/裁剪/质量状态、质量检查项、环境摘要、算法名称/版本/配置、限制与禁止性表述、完整报告章节。

## 4. 澄清恢复演示（1 分钟）

1. 点顶部品牌回 `/workspace`（区域保留为已选）。
2. 点快捷「只分析现状（触发澄清）」→ 开始分析。
3. 任务进入「等待澄清」，左侧出现澄清表单：缺少 `newFacilityCount` 必填且无安全默认值，说明原因/范围 1–12/单位 个；右侧显示等待状态，结果接口返回 409 `RESULT_NOT_READY`。
4. 输入例如 `2` → 「提交澄清并继续任务」→ 任务自动重新连接并完成，**同一 taskId**；参数来源变为 USER_EXPLICIT、userConfirmed=true。
5. 说明 MVP 恢复方式是读取合并后的显式配置并在同一 taskId 上重新入队执行（不是 LangGraph interrupt 就地恢复）；澄清事件后当前 SSE 流结束，前端提交后重新连接并按 eventId 去重。

## 5. 可信度与边界总结（30 秒）

- REAL 失败不静默回退；MOCK 全链路标识；AUTO 降级有事件/元数据/摘要/图层披露。
- 没有人口数据 → 只称“需求代理估计”，不叫真实人口覆盖率。
- 覆盖是欧氏距离缓冲区口径，网络覆盖未启用；路网诊断仅环境参考，不宣称真实步行可达性。
- 桥隧标签为 OSM way 数、缺失只说明证据不足；OSM 为本地快照、高德分页可能截断（均产生 DEGRADED 警告）。
- 候选点不等于可建设地块/审批通过；报告为辅助决策依据，不替代实地踏勘与专业审查。
- 运行限制：MVP 单 Worker、内存状态，重启丢任务；无任务历史持久化。

## 6. 可选：真实数据命令（不依赖浏览器）

```powershell
# 1) 地址缓冲区（REAL）
$region = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/regions/address-buffer -ContentType 'application/json' -Body '{"address":"深圳大学","city":"深圳市","radiusMeters":3000}'
# 2) 创建 REAL 任务（DeepSeek 解析数量/半径）
$body = @{ region = @{ regionId = $region.data.regionId }; applicationType = 'PHARMACY'; userPrompt = '分析当前药店覆盖情况，并推荐 3 家药店，服务半径 500 米'; dataMode = 'REAL' } | ConvertTo-Json -Depth 5
$task = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/analyses -ContentType 'application/json' -Body $body
# 3) 轮询 /api/v1/tasks/{taskId}，随后读取 /result、/candidates、/layers；或打开 http://127.0.0.1:5173/tasks/{taskId}
```

（真实任务耗时约 30 秒；高德免费 Key 有限速，已内置 0.4s 间隔与有限退避重试。）

## 7. 截图索引

| 文件 | 展示内容 |
|---|---|
| `docs/screenshots/01-workspace-initial.png` | 三栏工作台初始空状态 |
| `docs/screenshots/02-region-drawn.png` | 地图矩形绘制完成、区域标准化摘要 |
| `docs/screenshots/03-result-summary.png` | MOCK 分析摘要：覆盖率、需求代理、MCLP 选中绿色标记、AI 解读 |
| `docs/screenshots/04-candidates.png` | 候选点列表 + 评分分项详情 |
| `docs/screenshots/05-whatif.png` | What-if 1/2/3 家卡片与对比图 |
| `docs/screenshots/06-data-quality.png` | 数据质量、来源/转换链、MOCK 披露 |
| `docs/screenshots/07-clarification.png` | 等待澄清表单与等待状态 |
| `docs/screenshots/08-clarification-completed.png` | 澄清恢复同任务完成 |
| `docs/screenshots/09-real-analysis.png` | REAL 真实数据任务（152 药店 / 80 候选 / 3 选中） |
| `docs/screenshots/10-real-candidates.png` | REAL 候选点详情与道路图层渲染 |
