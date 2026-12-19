# 演示脚本（约 6–9 分钟）——对话主入口版

> 推荐环境：后端已启动（`backend` 目录：`.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1`），前端已启动（`frontend` 目录：`npm run dev`），浏览器打开 `http://127.0.0.1:5173/workspace`。后端 `.env` 配置了 DeepSeek 与高德 Web 服务 Key 且本地 PBF 存在时可演示 **REAL**；否则选择 **MOCK** 演示完整流程（所有位置、事件、结果都会明确标注 MOCK）。区域/意图解析走真实 DeepSeek + 高德（或规则回退），MOCK 只影响下游空间数据。

## 0. 界面与原则（1 分钟）

- 顶部：城域智脑 CityDomain Brain、示范场景 药店 PHARMACY、MVP 单 Worker·内存存储、后端在线状态。
- 三栏：**左栏 = Agent 对话主入口**（顶部上下文状态条 → 历史消息/区域确认卡/澄清卡 → 任务过程（有任务时）→ 快捷提示词 + 输入框 + 数据模式 + 发送/开始分析）；中间地图/图层/绘制工具；右侧摘要/候选点/方案对比/数据与口径。
- 强调：**发送只做“解析区域 + 地图定位 + 参数回显”，未确认前不会创建长耗时任务**；确认通过「开始分析」按钮或回复“开始分析”完成。Agent 只理解/编排；覆盖率、评分、优化解由后端确定性 GIS/CP-SAT 计算；结果始终带数据来源、口径、质量与限制。

## 1. 对话一句话解析区域与需求（1–2 分钟）

1. 初始左栏：上下文状态条显示 `区域：未选择 | 半径 默认 800m | 新增数量待解析 | REAL`；主区域是欢迎语和对话区，底部是输入框。等待 AI 回复时只显示转圈；页头只保留品牌，不再显示示范场景/内存存储/后端在线标签和本轮审计。
2. 在输入框输入：**“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”** → 点「发送」。（只输入“南山区”会因跨市重名被要求补充上级城市，不再猜测默认城市。）
   - 观察：Agent 回复“已解析区域：深圳市南山区（行政区…高德 GCJ-02 → 内部 WGS84…面积约 200.75 km²）。已在地图上定位该区域。参数：推荐新增药店 3 家、服务半径 800 米（LLM 解析）；回复‘开始分析’…”；地图自动缩放到南山区并绘制行政区边界；出现**区域确认卡**（名称/类型/来源/坐标/几何/面积/顶点 + 开始分析）；状态条变为 `已选区域：深圳市南山区 · 行政区 | 半径 800m | 新增 3 家 | REAL`。
   - **此时 URL 仍是 /workspace，没有创建任务**。演示“先确认后执行”。
3. 其他自然语言例子（可重新开会话或直接追问切换）：
   - **地址 + 半径**：`在深圳大学附近 3 公里内分析药店覆盖` → 区域意图 `ADDRESS_BUFFER`、`radiusMeters=3000`（地址周边范围不是药店服务半径）；后端高德地理编码后转 WGS84、UTM 米制 buffer 输出 Polygon 28.26 km²；地图画出服务端返回的圆缓冲区并定位。
   - **指代绘制/当前区域**：先在地图上画矩形（左上工具栏「矩形」，按住拖拽释放）→ 对话自动出现“已锁定你绘制的区域：Polygon，约 X km²，N 个顶点（源 GCJ02 → 内部 WGS84）” → 再输入 `分析我刚才画的区域，推荐 2 家药店`（或直接只填需求，保留当前区域）。**圈中后在地图上右键可取消选中**；绘制过程中右键或 Esc 取消绘制。
   - **修改**：`只分析现状，不推荐新增药店` / `改成只分析现状` → `newFacilityCount=0`；`服务半径改成 1000 米` / `把半径改成1000米`；`推荐 2 家`；可连续追问，未提到的旧参数/区域沿用。
4. 缺参数演示：用新会话输入 **“在深圳大学附近 3 公里内分析药店覆盖”**（未说推荐几家）：
   - 区域仍会解析/定位并出现确认卡，但开始按钮**禁用**；对话内出现 **Agent 澄清卡**（推荐新增药店数量 0–12 家），提示“Agent 不会猜测缺失参数”；不会创建任务。
   - 可直接点 **「只分析现状（0 家）」**，或在卡片里填数字点「确认补充」，或继续在输入框回复“只分析现状”/“推荐 2 家”。补齐后确认卡启用；对话回执“参数已补充完整…”。

## 2. 对话修改 + 上下文 chips + 数据模式 + 地图（1 分钟）

- 不再提供 **精确设置抽屉 / 手动填写地点表单**（前端组件、设置状态与后端 `/regions/geocode`、`/regions/administrative`、`/regions/address-buffer` 接口均已移除）；区域解析只通过 Agent 对话（行政区 / 地址+半径）或地图圈选。
- 用自然语言继续修改参数，例如“把服务半径改成 1000 米”“推荐 2 家”“改成只分析现状” → 上下文 chips 立即回显（来源 `LLM_PARSED`，覆盖旧值）；未提到的区域/其他参数保留。缺失数量时仍可在对话内澄清卡补充。
- 数据模式：REAL / MOCK / AUTO 在输入框下方直接选择。
- 地图左上只保留 **浏览 / 矩形 / 多边形** 工具；高德底图下矩形按住拖拽释放、多边形逐点单击+双击结束（至少 3 点）；Esc/取消。高德 MouseTool 输出 GCJ-02，前端以 `coordinateSystem:"GCJ02"` 提交后端专用纠偏；若回退到内置 WGS84 矢量画布，则按矢量交互（Enter/点回首点）并提交 `coordinateSystem:"WGS84"`。两种引擎最终都由后端标准化为闭合 Polygon。**圈中/解析区域后，在地图上右键可取消选中**（清空区域、确认卡和地图区域图层）；绘制过程中右键或 Esc 取消绘制。
- 快捷提示词（保留）：`推荐 3 家药店`、`只分析现状`、`What-if 1 / 2 / 3 家`、`阈值 1.2 公里`；点击后填入输入框，可改再发送。

## 3. 确认并观察结果（2 分钟）

1. 确认区域/参数后，点确认卡或输入框旁的 **「开始分析」**（或在输入框回复 **“开始分析” / “确认” / “执行”**）→ 自动进入 `/tasks/:taskId`。左侧保留任务过程卡片（阶段/事件/取消，不显示伪造百分比），上方对话历史仍在。
2. 地图默认图层：分析区域边界（深色）、现有覆盖区（蓝色半透明）、未覆盖/薄弱区（橙色斜线/浅橙填充）、现有药店 POI（红点）、候选点（橙色未入选小点；**绿色带数字为 MCLP 选中**；数字为选中集合内标记序号，不代表优先级）。悬停 POI/候选点看 tooltip；点击候选点高亮并在右栏展示详情。MOCK 任务右上角及图层控制有 MOCK 提示。
3. 右上「图层控制」：按需勾选 `道路`、`水系`、`桥梁/隧道`、`需求代理网格（非人口）`、`候选点服务范围`；图层几何由独立 GeoJSON 接口懒加载。
4. 右侧：
   - **摘要**：面积覆盖率（分子/分母/半径/方法）、未覆盖面积、药店数、需求代理基线、MCLP 推荐数量/状态、模型推算新增后代理覆盖率；参数来源标签（用户显式/LLM 解析值/行业默认）；AI 解读徽标（DeepSeek 润色且数字校验通过，或确定性模板）。
   - 滚动看 Top10 候选评分条形图（绿色=MCLP 选中）与环境摘要（道路长度/密度、水系、桥隧标签、路网诊断；网络覆盖未启用说明）。
   - **候选点**：顶部说明 `selectionMethod` 与优化状态；列表左序号是单点评分名次，绿色徽标是 MCLP 选中；点任一行查看评分分项（原始值/归一化/原始权重/实际权重/贡献、不可用维度）、理由、限制、坐标与覆盖增益。
   - **方案对比**：基线 + 新增 1/2/3 家卡片（状态/选中候选/需求代理覆盖率前后/提升/新增权重/耗时/gap）与 ECharts 对比图；同一快照/网格/候选/半径，比较代理需求权重口径而非面积/人口。
   - **数据与口径**：数据模式披露、质量警告、每个数据集 provider/源坐标→内部坐标/转换链/许可与署名/裁剪/质量状态、算法版本/配置、限制与完整报告。

## 4. 追问与“只分析现状”（1 分钟）

1. 点顶部品牌回 `/workspace`（对话历史、草稿区域/参数保留，任务过程隐藏）。
2. 在输入框输入 **“改成只分析现状”** → Agent 回复“已沿用当前区域…仅分析现状，不推荐新增药店…服务半径…”；状态条新增数量变为 `仅分析现状`，区域/已确认半径保留；**仍先出现确认卡，不自动建任务**。
3. 点确认卡「开始分析」→ 新任务完成但为 **仅现状覆盖**：
   - 结果 `optimization.status=SKIPPED_COVERAGE_ONLY`、`selectionMethod=NONE_COVERAGE_ONLY`、`hasSolution=false`、无选中候选；没有候选点/候选服务范围图层，不运行单点评分/MCLP/What-if；不提供选址推荐。
   - 仍完整输出面积覆盖率、未覆盖面积、需求代理基线、环境摘要与可追溯报告；指标卡“选址优化：未启用（仅分析现状…）”，候选页说明“仅分析现状覆盖（未启用选址优化）”，方案对比为空说明，不显示红色失败态。
   - 若想恢复推荐：抽屉/上下文 chip 或对话把新增数量改为 1–12 家（如“推荐 2 家”），确认后再跑。
4. 说明任务级澄清 API 仍支持 `/tasks/{id}/clarifications` 的同一 taskId 恢复；对话主入口的缺参澄清发生在 `/agent/parse` 的 `needsClarification` 阶段（尚未创建任务）。

## 5. 可信度与边界总结（30 秒）

- **来源保留**：对话解析值 `LLM_PARSED`；抽屉/确认卡/澄清卡手动改的值 `USER_EXPLICIT`；行业默认值 `APPLICATION_DEFAULT`；确认后 `/analyses` 分别携带 `parsedParameters` / `analysisConfig`，不把 LLM 值伪装成用户显式输入；非法 LLM 值进入 NEEDS_CONFIRMATION 澄清，不被默认值覆盖。
- REAL 失败不静默回退；MOCK 全链路标识；AUTO 降级有事件/元数据/摘要/图层披露。
- 没有人口数据 → 只称“需求代理估计”，不叫真实人口覆盖率；覆盖是欧氏距离缓冲区，网络覆盖未启用，路网诊断仅环境参考。
- 桥隧标签为 OSM way 数、缺失只说明证据不足；OSM 为本地快照、高德分页可能截断（均产生 DEGRADED 警告）。
- 候选点不等于可建设地块/审批通过；报告为辅助决策依据，不替代实地踏勘与专业审查。
- 运行限制：MVP 单 Worker、内存状态，重启丢任务/区域/结果/事件/**对话草稿**；无任务历史持久化；`/agent/parse` 也是内存草稿。

## 6. 可选：真实数据命令（不依赖浏览器）

```powershell
# 0) 对话式预解析（只定位区域/回显参数，不创建任务）
$parse = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/agent/parse -ContentType 'application/json' -Body (@{ sessionId='demo_real'; userPrompt='在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米' } | ConvertTo-Json)
$regionId = $parse.data.regionResolved.regionId
$parse.data.draft.parameters   # 查看解析参数/来源
# 1) 用户确认后创建 REAL 任务（携带已确认解析值；analysisConfig 表示用户显式修改）
$body = @{ sessionId='demo_real'; region = @{ regionId = $regionId }; applicationType = 'PHARMACY'; userPrompt = '在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米'; dataMode = 'REAL'; parsedParameters = @{ newFacilityCount=2; serviceThresholdMeters=500 } } | ConvertTo-Json -Depth 6
$task = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/analyses -ContentType 'application/json' -Body $body
# 2) 轮询 /api/v1/tasks/{taskId}，随后读取 /result、/candidates、/layers；或打开 http://127.0.0.1:5173/tasks/{taskId}
```

（本轮真实对话任务约 13 秒，视高德配额/网络/DeepSeek 延迟而变化；高德免费 Key 有限速，已内置 0.4s 间隔与有限退避重试。）

## 7. 截图索引（当前新对话 UI）

| 文件 | 展示内容 |
|---|---|
| `docs/screenshots/01-workspace-initial.png` | 对话主入口初始空状态、上下文状态条 |
| `docs/screenshots/02-conversation-region-confirmed.png` | 自然语言“南山区…”→ Agent 回复、地图定位、区域确认卡 |
| `docs/screenshots/03-dialogue-radius-updated.png` | 对话输入“把服务半径改成 1000 米”后上下文更新；区域/数量保留 |
| `docs/screenshots/04-result-summary.png` | 确认后 MOCK 摘要：覆盖率/候选/绿色选中/AI 解读 |
| `docs/screenshots/05-candidates.png` | 候选点列表 + 评分分项详情 |
| `docs/screenshots/06-whatif.png` | What-if 1/2/3 家卡片与对比图 |
| `docs/screenshots/07-data-quality.png` | 数据质量、来源/转换链、MOCK 披露 |
| `docs/screenshots/08-followup-coverage-only.png` | 返回工作台输入“改成只分析现状”后的待确认状态 |
| `docs/screenshots/09-coverage-only-result.png` | 仅现状覆盖结果：未启用选址优化、无候选但覆盖/需求基线完整 |
| `docs/screenshots/10-coverage-only-candidates.png` | 仅现状候选页：空候选说明（不是红色失败态） |
| `docs/screenshots/11-address-clarify.png` | 地址+半径缺新增数量：区域确认卡禁用 + 对话内 Agent 澄清卡 |
| `docs/screenshots/12-address-clarification-confirmed.png` | 澄清卡「只分析现状（0 家）」后确认卡启用 |
| `docs/screenshots/13-address-coverage-only-result.png` | 输入“开始分析”文本确认后的地址仅现状结果 |
| `docs/screenshots/14-drawing-auto-sync.png` | 地图矩形绘制后自动写回 regionStore 并在对话中锁定 |
| `docs/screenshots/15-drawing-coverage-only-result.png` | 绘制区域（GCJ02 源）仅现状结果 |
| `docs/screenshots/17-real-confirm.png` | 真实数据模型/区域/参数确认卡（REAL，未确认不建任务） |
| `docs/screenshots/18-real-analysis-chat.png` | 本轮 REAL 真实任务：152 药店 / 80 候选 / 2 选中 / 覆盖率 71.5% |
| `docs/screenshots/09-real-analysis.png` | 打开本轮 REAL 任务页（新 UI）：摘要、地图、图层 |
| `docs/screenshots/10-real-candidates.png` | REAL 候选点 marker 点击详情与道路图层 |
