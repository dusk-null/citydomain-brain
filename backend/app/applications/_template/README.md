# 新增行业应用（配置驱动）

无需编写 Python 策略类或修改 GIS 代码：在 `backend/app/applications/` 下新建一个目录并放入
`config.json`，重启后端即可。注册表 `ApplicationRegistry` 启动时会自动发现 `*/config.json`
（`_` 开头的目录如 `_template` 不加载）。参考本目录的 `config.example.json`。

## 步骤

1. 复制 `config.example.json` 到 `backend/app/applications/<你的行业>/config.json`（例如 `hospital/config.json`）。
2. 修改以下核心字段：
   - `applicationType`：大写字母/数字/下划线（如 `HOSPITAL`），前端/接口传 `applicationType` 使用该值；
   - `displayName`：结果页/报告标题；
   - `facilityLabel`：设施称谓（如 `医院`），会用于失败提示、图层标题、报告文案；
   - `aliases`：自然语言别名（如 `医院、诊所`），规则解析/LLM 提示据此识别行业并判定“不支持的其他设施”；
   - `facilityPoiKeywords`：高德 POI 检索关键词；`diagnosticKeywords`：缺数据时周边诊断关键词；
   - `osmFallback`：高德无结果时 OSM Overpass 备用真实源标签（`key/value` + `datasetType`）；不配置则无备用源；
   - `parameterSpecs`：参数名/类型/范围/默认值（通用参数治理、澄清与校验直接复用）；
   - `internal`：需求网格/候选/水体排除/What-if 等确定性算法参数；
   - `scoring`、`disclaimers`：候选单点评分权重与行业披露文案。
3. 运行校验测试或重启后端；`/api/v1/analyses` 的 `applicationType` 即可使用新行业。
   可在运行期用 `ApplicationRegistry.register_config(config)`（测试/插件）注册，无需重启。

## 当前仍需行业专用配置/适配的部分

- 内部主数据层键名仍沿用 `pharmacies`（表示“主要设施 POI”数据集），避免破坏既有图层/评分/证据契约；
  `datasetType` 仍为 `PHARMACY_POI` 作为兼容标识（Mock 与真实数据源一致）。
- 前端文案（结果页部分静态说明如“现有药店 POI”图例标题来自后端图层 title，已跟随 `facilityLabel`；
  指标卡中少量固定中文说明仍按药店措辞，可在 `frontend/src/components/analysis/*` 做文案层适配）。
- LLM 提示词：需求解析提示词已按已注册行业动态生成；工具循环/寒暄提示中的个别示例句仍以药店为例，
  不影响解析与任务执行。

## 测试

`backend/tests/application/test_application_registry.py` 覆盖：自动发现、配置校验、运行期注册、
规则解析动态识别、以及注册新行业后 MOCK 任务端到端完成。
