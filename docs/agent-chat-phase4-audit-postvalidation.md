# 阶段 4：任务审计日志 + LLM 有限重试 + 确定性后置校验（`post_validate`）

> 阶段 1–3 见 [agent-chat-phase1.md](agent-chat-phase1.md)、[agent-chat-phase2.md](agent-chat-phase2.md)、[agent-chat-phase3-frontend.md](agent-chat-phase3-frontend.md)。本阶段补的是**任务执行图/LLM 审计链与后置校验**；前端主流程仍为 `/agent/chat`（未改前端）。仍未做：其余数据/GIS Skills、统一对话图节点、真实流式回复（见 §7）。

## 1. 新增/调整内容

### 1.1 LLM 解析（`RequestParser`，`app/agent/llm.py`）

- 结构输出改用 `llm.with_structured_output(ParsedRequest, include_raw=True)`，保留 `raw` 的 `content`（原始输出）与 `usage_metadata`（token 用量）。
- **有限重试**：`Settings.deepseek_parse_max_attempts`（默认 2 次尝试；可用 `.env` 的 `DEEPSEEK_PARSE_MAX_ATTEMPTS` 配置）。LLM 超时/异常/结构化解析为空/非法 JSON（`parsing_error`）时重试；重试耗尽後回退确定性 `rule_parse`，`source="RULE_FALLBACK"` 并在 `warning` / 审计里披露 `fallback_reason`，不伪装 LLM 成功。
- **元数据**：`ParseOutcome` 增加 `model / temperature / seed / prompt_version / raw_output / token_usage / attempts / fallback_reason`；Prompt 版本常量 `PARSE_PROMPT_VERSION="agent_parse_v1.0.0"`，解析温度常量 `PARSE_TEMPERATURE=0.0`；`Settings.deepseek_seed: int|None = None`（设置时经 `model_kwargs={"seed": …}` 传给 OpenAI 兼容接口；不设置时审计记录 `seed:null`，表示 Provider 默认）。
- `/agent/chat` 的对话解析与任务执行图的 `parse_intent` 共用 `RequestParser`，都可得到上述元数据。

### 1.2 LLM 解释润色（`ExplanationGenerator.polish`）

- 返回 dict 新增 `audit` 字段：`model / temperature(0.1) / seed / promptVersion("explanation_v1.0.0") / rawOutput / tokenUsage / attempts / validation / fallbackReason`。
- 既有的数字回查（`REJECTED_UNGROUNDED_NUMBERS` / `PASSED_NUMBER_GROUNDING` / `FALLBACK_TO_TEMPLATE`）保留；所有路径（无 LLM 的 `TEMPLATE_ONLY`、成功、拒绝、异常回退）都带 audit 元数据。
- 仍不调用任何工具、不计算指标。

### 1.3 任务审计日志（内存 MVP，只追加）

- `InMemoryStore` 增加 `_audit_logs`、`append_audit(task_id, entry)`、`get_audit_log(task_id)`；`create_task` 时为任务初始化空列表；`append_audit` 自动补 `taskId/at/seq`。
- 记录三类：
  - `parse_intent` / `kind="llm_parse"`：`source`、`model`、`temperature`、`seed`、`promptVersion`、`rawOutput`、`tokenUsage`、`attempts`、`fallbackUsed`、`fallbackReason`、`validation{status,errors}`、`parsedOutput`（经校验/合并后的结构化结果）。LLM 重试耗尽记 `FALLBACK_TO_RULE`；LLM 未启用记 `NOT_CALLED`；成功记 `PASSED`。
  - `generate_explanation` / `kind="llm_explanation"`：来自 `polish()["audit"]` 的模型/温度/seed/Prompt 版本/原始输出/token/尝试/validation/fallbackReason。
  - `post_validate` / `kind="deterministic_validation"`：后置校验报告（见 §2）+ `promptVersion="post_validate_v1.0.0"`。
- **`GET /api/v1/tasks/{task_id}/audit`**（无新增请求体；请求参数为路径 `task_id`，统一 envelope 返回）：
  ```json
  {
    "success": true,
    "data": {
      "taskId": "task_f5ef203b49f949ad",
      "count": 3,
      "entries": [
        {
          "seq": 1,
          "taskId": "task_f5ef203b49f949ad",
          "at": "2026-12-17T10:53:49.108Z",
          "stage": "parse_intent",
          "kind": "llm_parse",
          "source": "LLM",
          "model": "deepseek-chat",
          "temperature": 0.0,
          "seed": null,
          "promptVersion": "agent_parse_v1.0.0",
          "rawOutput": "{\"applicationType\":\"PHARMACY\",…}",
          "tokenUsage": {"input_tokens": 2322, "output_tokens": 88, "total_tokens": 2410},
          "attempts": 1,
          "fallbackUsed": false,
          "fallbackReason": null,
          "validation": {"status": "PASSED", "errors": []},
          "parsedOutput": {"applicationType": "PHARMACY", "goal": "COVERAGE_AND_SITING", "regionIntent": {"type": "ADDRESS_BUFFER"}}
        },
        {"seq": 2, "stage": "generate_explanation", "kind": "llm_explanation", "model": "deepseek-chat", "temperature": 0.1, "promptVersion": "explanation_v1.0.0", "attempts": 1, "validation": "PASSED_NUMBER_GROUNDING", "tokenUsage": {"input_tokens": 1792, "output_tokens": 181, "total_tokens": 1973}, "rawOutput": "…"},
        {"seq": 3, "stage": "post_validate", "kind": "deterministic_validation", "promptVersion": "post_validate_v1.0.0", "attempts": 1, "validation": {"version": "1.0.0", "passed": true, "fallbackApplied": false, "checks": [{"name": "schema", "passed": true}, {"name": "parameterSpecs", "passed": true}, {"name": "numberGrounding", "passed": true}, {"name": "referenceIds", "passed": true}, {"name": "bannedClaims", "passed": true}], "errors": []}}
      ]
    },
    "requestId": "…"
  }
  ```
  未知任务返回 404（`TASK_NOT_FOUND`）。`GET /tasks/{id}/result` 同时带 `audit{entries,count}` 与 `postValidation`，无需额外请求即可看到审计/校验摘要。
- 审计日志同样为**单 Worker 内存**：进程重启丢失；`seq` 只追加不重排。

### 1.4 后置校验 `post_validate`（新任务执行图节点；17 节点）

`app/agent/post_validation.py`（纯函数，`POST_VALIDATION_VERSION="1.0.0"`） + 节点 `WorkflowNodes.post_validate`：

`... → build_evidence → generate_explanation → post_validate → persist_result`

校验 5 项（`checks[].name`）：

| 检查 | 内容 | 失败处理 |
|---|---|---|
| `schema` | 证据必要字段/类型（`metrics/parameters/algorithms/quality/dataMode/selectedCandidateIds`，报告 `summary:str & sections:list`，解释非空 `narration:str`） | 结构性问题 → 节点抛 `AppError("POST_VALIDATION_FAILED", …, 422)`，任务显式失败，不伪装成功 |
| `parameterSpecs` | 对证据 `parameters` 中每个有效值再做 `ParameterSpec.validate`（含 required 参数存在/状态一致），防止非法值进入最终输出 | 同上（422 POST_VALIDATION_FAILED） |
| `numberGrounding` | 解释 `narration` 中每个数字必须能在结构化证据或模板摘要中回查（与既有润色数字校验独立二次检查） | **解释类失败 → 回退模板**：`narration=template_summary`、`llmUsed=false`、`validation="REJECTED_POST_VALIDATION"`、`warning="后置校验未通过，已回退模板化解释：…"`、`rejectedNumbers` 填入违规数字；任务仍 COMPLETED（模板/证据是确定性的） |
| `referenceIds` | 解释中出现的 `cand_* / region_* / task_*` ID 必须存在于证据（`selectedCandidateIds/topCandidates/…`）或模板摘要 | 同上 → 回退模板 |
| `bannedClaims` | 正向禁用表述：`已批准`、`审批通过`、`可建设地块`、`可合法建设`、`真实人口覆盖率`；明确否定语境（前 14 字内有 `不/非/未/无/禁止/避免/不得/不能/不可/并非/不是/不等于/…`）不算违规 | 同上 → 回退模板 |

- `validate_outputs(evidence, report, explanation, template_summary, strategy)` 返回：
  `{version:"1.0.0", passed:bool, checks:[{name,passed}], errors:[{check,message,details?}], fallbackApplied:bool, fallbackReason?}`。
- 校验结果（即使失败）写入审计日志（`deterministic_validation`）并进入 `result.postValidation`；解释回退时 warnings 追加说明，最终 `result.explanation` 为模板化解释（`llmUsed=false`、`validation="REJECTED_POST_VALIDATION"`）。
- 节点顺序变更：任务执行图从 16 → **17 节点**（README/实现说明/开发报告已同步）；未新增/修改 SSE 事件，`GET /tasks/{id}/audit` 是普通任务读取接口，对前端 SSE parser/事件契约无影响。

### 1.5 配置项

| 配置（`.env`） | 默认 | 说明 |
|---|---|---|
| `DEEPSEEK_SEED` | `None` | 可选；设置时经 `model_kwargs={"seed": seed}` 传给 ChatOpenAI（OpenAI 兼容接口）；写入审计 `seed`；默认 null 表示 Provider 默认 |
| `DEEPSEEK_PARSE_MAX_ATTEMPTS` | `2` | 解析 LLM 超时/非法结构等失败后的最大尝试次数（之后回退规则，source=RULE_FALLBACK + fallbackReason） |
| 既有 `AGENT_LLM_ENABLED` / `AGENT_EXPLANATION_ENABLED` | true | 关闭/无 Key 时对应调用不发出，审计分别为 `RULE/NOT_CALLED`、`TEMPLATE_ONLY` |

## 2. 改动文件（阶段 4）

新增：
- `backend/app/agent/post_validation.py`
- `backend/tests/agent/test_audit_post_validation.py`（6 项）
- `docs/agent-chat-phase4-audit-postvalidation.md`（本文档）

修改：
- `backend/app/agent/llm.py`：RequestParser 有限重试 + include_raw 元数据 + ParseOutcome audit 字段；ExplanationGenerator audit 元数据；Prompt 版本/温度常量
- `backend/app/core/config.py`：`deepseek_seed`、`deepseek_parse_max_attempts`
- `backend/app/infrastructure/store.py`：`_audit_logs`、`append_audit`、`get_audit_log`
- `backend/app/agent/graph/nodes.py`：`parse_intent` 写审计、`generate_explanation` 写审计、新增 `post_validate`、`persist_result` 写入 `postValidation`/`audit`（result）
- `backend/app/agent/graph/state.py`：`post_validation` 字段
- `backend/app/agent/graph/builder.py`：注册 `post_validate` 节点 + 边；`NODE_NAMES` 17 项
- `backend/app/application/task_service.py`：`get_audit_log` 用例
- `backend/app/api/v1/tasks.py`：`GET /tasks/{task_id}/audit`
- README / 实现说明 / 开发报告 / 测试报告：节点数 16→17、计数 225→231、审计/后置校验说明

## 3. 启动与自测

```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m pytest tests/agent/test_audit_post_validation.py -q

# 手工：读取已完成任务审计/结果
Invoke-RestMethod http://127.0.0.1:8000/api/v1/tasks/<taskId>/audit
Invoke-RestMethod http://127.0.0.1:8000/api/v1/tasks/<taskId>/result
```

### 实测结果（2026-12-17）

- Ruff `All checks passed!`；后端全量 **231 passed, 1 skipped, 874 warnings**（新增 6 项全过，既有 225 项无回归）。
- 新增 6 项（`tests/agent/test_audit_post_validation.py`）：
  1. 解析 stub 首次超时 → 重试成功；`attempts=2`、`model/temperature/seed/promptVersion/rawOutput/tokenUsage` 正确；
  2. 解析 stub 连续非法 JSON → `RULE_FALLBACK`、尝试 2 次、保留 raw/token/fallbackReason/warning；
  3. 解释 stub → audit 元数据（model/temperature/seed/promptVersion/raw/token/validation）；
  4. MOCK 任务完成 → `result.postValidation` 5 项全 true、`result.audit` 3 条（llm_parse/llm_explanation/deterministic_validation）、`GET /tasks/{id}/audit` 与 result audit 一致、seq 连续、未知任务 404；
  5. monkeypatch 解释为“已批准…可建设地块…真实人口覆盖率 99%…cand_999” → `postValidation` 的 numberGrounding/referenceIds/bannedClaims 均 false、`fallbackApplied=true`，任务仍 COMPLETED，最终解释回退模板、`llmUsed=false`、`validation=REJECTED_POST_VALIDATION`、warnings/审计记录；
  6. 纯函数：否定语境“不等同于可建设地块/不是真实人口覆盖率”通过；正向禁用表述、编造数字被驳回。
- **真实 DeepSeek + 高德 + MOCK 下游 冒烟**（session `live_audit_phase4`，task `task_f5ef203b49f949ad`）：
  - `/agent/chat` 地址解析 `parseSource=LLM, canConfirm=true`；确认 `开始分析`（MOCK）→ task COMPLETED（task error None）；
  - `result.postValidation.passed=true, fallbackApplied=false`, checks 全 true；`result.explanation.llmUsed=true, validation=PASSED_NUMBER_GROUNDING`；
  - `GET /tasks/{id}/audit` → count 3：
    - llm_parse：`model=deepseek-chat, temperature=0.0, seed=null, promptVersion=agent_parse_v1.0.0, attempts=1, fallbackUsed=false, tokenUsage={input_tokens:2322, output_tokens:88, total_tokens:2410}`，`rawOutput` 长 294，validation PASSED；
    - llm_explanation：`model=deepseek-chat, temperature=0.1, promptVersion=explanation_v1.0.0, attempts=1, validation=PASSED_NUMBER_GROUNDING, tokenUsage={input_tokens:1792, output_tokens:181, total_tokens:1973}`，rawOutput 长 298；
    - deterministic_validation：passed true, fallbackApplied false。
  - 真实任务 `result.audit.count=3` 与独立接口一致。
- 前端未改；上一阶段前端检查结果仍为 typecheck/lint/10 tests/build 通过（本阶段无前端代码改动，仅文档）。

## 4. 未完成项（下一轮继续，目标保持 active）

- **其余 Skills/统一对话图节点未做**：`map.locate_region`、`data.fetch_pharmacy_poi`、`data.fetch_roads`、`data.fetch_waterways`、`spatial.normalize`、`environment.detect`、`coverage.euclidean`、`candidate.generate_and_score`、`optimization.solve_mclp`、`explanation.compose` 仍由 TaskExecutor 既有 17 节点确定性任务图执行，不在 `container.skills` 白名单；对话图仍 8 节点，未包含 `task/analysis → build_evidence → generate_explanation → post_validate` 统一节点。
- `/agent/chat` 对话回合自身的 LLM 原始输出/token 目前只在 `ParseOutcome` 中可取得，**未写入会话级持久审计**；任务级审计记录的是任务执行图 `parse_intent` + 解释调用。若需全链路审计，下一阶段把对话图解析/调用也接到审计存储（以 session/turn 为 key）并可查询。
- 超时强制中断（timeout 参数仅由 ChatOpenAI 客户端超时控制，无硬中断/预算），通用 Skill 重试/Token 耗时预算/工具循环上限/State 序列化失败兜底仍未实现。
- 前端尚未展示 `postValidation`/audit 日志（可在 DataQualityNotice/调试面板展示）；真实 token 级流式回复仍未实现；`AgentUiMessageType` 已定义但无统一 `timeline` 序列化。
- 说明：`seed` 默认 null（不向 Provider 发送）；配置 `DEEPSEEK_SEED` 后记录实际传入值，但本次实测未设置该值。
- 单 Worker 内存 TaskStore/审计日志/会话草稿重启丢失的 MVP 限制不变。
