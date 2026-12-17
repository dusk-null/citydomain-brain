# 阶段 15：任务审计追加 `skill_call`（记录任务图实际经 SkillRegistry 执行的工具） + 前端审计明细展示

> 阶段 14 见 [agent-chat-phase14-optimization-skill.md](agent-chat-phase14-optimization-skill.md)；阶段 1–13 见前序文档。
> 本阶段把任务图中**实际经 SkillRegistry 执行的 5 个节点工具调用**写入任务审计日志（`kind="skill_call"`），并在前端「数据与口径 → 后置校验与任务审计」明细中展示；此前只有 Planner 标记/既有节点审计，无法逐次回看工具调用。

## 1. 后端：`skill_call` 审计条目

- `WorkflowNodes._audit_skill(task_id, stage, result)`（`backend/app/agent/graph/nodes.py`）：
  ```python
  self.store.append_audit(task_id, {
      "stage": stage,                       # 任务节点阶段名
      "kind": "skill_call",
      "skill": result.name,                 # 白名单 Skill 名
      "skillVersion": result.version,
      "status": result.status,              # SUCCESS | FAILED
      "attempts": result.attempts,
      "elapsedMs": round(float(result.elapsed_ms), 3),
      "error": result.error,                # None（成功）或 {code,message,details}
      "outputKeys": sorted(result.output.keys()) if isinstance(result.output, dict) else [],
      "model": None, "temperature": None, "seed": None, "promptVersion": None,
      "rawOutput": None, "tokenUsage": None,
      "validation": {"status": result.status, "errors": []},
  })
  ```
  由 `InMemoryStore.append_audit` 自动补 `taskId/at/seq`，与阶段 4 的 `llm_parse/llm_explanation/deterministic_validation` 同属一个任务审计日志（同一只追加序列，`seq` 连续）。
- 插入位置（每处 `skills.execute` 返回后立即记录，**失败也会记录**，随后才按失败处理）：
  1. `normalize_spatial_data` → `spatial.normalize`；
  2. `detect_environment` → `environment.detect`；
  3. `run_coverage_analysis` → `coverage.euclidean`；
  4. `run_optimization` → `optimization.solve_mclp`（主解 + What-if 每个设施数量场景各记录一条；同一任务可能有多条）；
  5. `generate_explanation` → `explanation.compose`（后接既有 `llm_explanation` 审计条目）。
- 既有 `GET /api/v1/tasks/{id}/audit` 与 `result.audit{entries,count}` 直接包含这些条目，无需新接口/新 schema 文件；任务审计 count 会增加（典型完整任务 MOCK：`llm_parse` 1 + `skill_call` 7（含 MCLP 主解+2 个 What-if）+ `llm_explanation` 1 + `deterministic_validation` 1 = 10 条）。
- 注意：`task.create_analysis`（对话图执行）与区域 Skills 不写入任务审计（属于对话回合 `turnAudit`/`skillCalls`）；仍只在 `AgentChatResponse.skillCalls` 中。

## 2. 前端：审计明细展示 `skill_call`

`frontend/src/components/analysis/DataQualityNotice.vue`：
- `auditRowTitle(entry)`：`kind==="skill_call"` 时显示 `SkillRegistry · <skill>`；其他沿用阶段标签（需求解析/解释生成/后置校验）。
- 审计明细每行：
  - `skill_call`：`SUCCESS · v1.0.0 · 1 次 · 3 ms · normalize_spatial_data`（显示 status/版本/attempts/耗时/节点阶段），不显示模型/Prompt/token（确定性工具未调用 LLM）；
  - 非 `skill_call`：保留原 LLM 元数据行（模型/温度/Seed/Prompt/Token/校验）。
- 审计摘要文案更新为「…Token 用量、SkillRegistry 调用、校验与回退记录（只读）」。
- `AgentAuditEntry` 类型已有索引签名，无需改类型。
- 实测任务 `task_679ce9ea5a344c3d`（阶段 15 E2E）数据与口径页展开审计：
  `#1 llm_parse`、`#2 SkillRegistry · spatial.normalize`、`#3 SkillRegistry · environment.detect`、`#4 SkillRegistry · coverage.euclidean`、`#5–#7 SkillRegistry · optimization.solve_mclp`（主解 ~1140ms + What-if ~77ms/~108ms）、`#8 SkillRegistry · explanation.compose`（~876ms）、`#9 解释生成 llm_explanation`、`#10 后置校验 deterministic_validation`；共 10 条。
- 截图 `docs/screenshots/19-audit-postvalidation.png` 已刷新（展开 10 条明细，可见 skill_call 行）。

## 3. 测试与验证（Stage 15）

```powershell
cd backend
.\.venv\Scripts\python.exe -m ruff check app tests scripts\benchmark.py scripts\eval_agent_live.py
.\.venv\Scripts\python.exe -m pytest tests/agent/test_audit_post_validation.py -q
.\.venv\Scripts\python.exe -m pytest tests -q
cd ..\frontend
npm run typecheck && npm run lint && npm run build
node scripts/e2e-mock.mjs
```

实测（2026-12-17，阶段 15）：
- Ruff 通过；后端全量 **257 passed, 1 skipped, 1197 warnings**（测试数持平；阶段 4 审计测试已更新断言）。
- 更新 `tests/agent/test_audit_post_validation.py::test_task_result_has_audit_log_post_validation_and_audit_endpoint`：
  - `kinds[0]=="llm_parse"`、`kinds[-2:]==["llm_explanation","deterministic_validation"]`、中间均为 `skill_call`；
  - `skill_call` 的 skill 集合涵盖 `spatial.normalize/environment.detect/coverage.euclidean/optimization.solve_mclp/explanation.compose`；每条 `status=SUCCESS, attempts>=1, elapsedMs>=0, skillVersion=1.0.0, outputKeys=list, validation.status=SUCCESS, error=None`；`spatial.normalize` 的 stage=`normalize_spatial_data`；
  - 原 `llm_explanation`/`deterministic_validation` 条目按 kind 查找仍断言 promptVersion/validation；`/tasks/{id}/audit` 与 `result.audit` 仍一致。
- 其他审计/后置校验/任务测试全部通过。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm run build` 通过（770 modules；JS 1,453.59 kB / gzip 494.95 kB；CSS 66.69 kB / gzip 12.28 kB）；`npm test` 10 passed（阶段 11 起未变）。
- **E2E-MOCK ALL GOOD（阶段 15 后端 + 前端）**：流式解析 2726ms → 确认卡 → 改半径 1000m → 流式确认 → `task_679ce9ea5a344c3d` COMPLETED（16 设施/65 候选/3 picked；`count=LLM_PARSED(3)`、`radius=USER_EXPLICIT(1000)`；What-if 3 场景；数字证据校验通过）→ 仅现状 → `task_e8d183b512644852` `SKIPPED_COVERAGE_ONLY`（无候选）→ 刷新恢复；截图 01–10 刷新。
- **审计 UI 实测**（临时 Playwright 检查脚本，已删除）：打开 `task_679ce9ea5a344c3d` → 数据与口径 → 展开审计明细可见 10 条（含 7 条 skill_call：spatial.normalize/environment.detect/coverage.euclidean/optimization.solve_mclp ×3/explanation.compose）；截图 19 刷新。
- 后端/前端已重启到阶段 15：`http://127.0.0.1:8000`、`http://127.0.0.1:5173/workspace`。

## 4. 未完成项（目标仍 active）

- 仍只有 5 个任务节点（spatial.normalize、environment.detect、coverage.euclidean、optimization.solve_mclp、explanation.compose）经 Registry 执行并产生 `skill_call` 审计；**剩余 5 个 `task_executor_equivalent` 工具** `map.locate_region`、`data.fetch_pharmacy_poi/roads/waterways`、`candidate.generate_and_score` 仍由任务图直接调用 Application/算法，无 `skill_call` 条目。
- `task.create_analysis`（对话图）与区域 Skills 不写入任务审计（仅对话 `turnAudit`/`skillCalls`）；`skill_call` 不记录完整工具输入/输出（只 outputKeys，避免审计过大/敏感）；`optimization.solve_mclp` 每次 What-if 求解都会追加一条（条目数随 whatIfCounts 增加）。
- 未做：token 级 LLM 流式文本、统一序列化 `timeline`、多 Worker/持久化；单 Worker 内存 TaskStore/审计日志/会话草稿/toolbox 缓存重启丢失；阶段 6 预算为节点边界协作式检查；`candidate.generate_and_score` 尚未输出 weights/covering 自动串联。

## 5. 改动文件（Stage 15）

新增：
- `docs/agent-chat-phase15-skill-call-audit.md`

修改：
- `backend/app/agent/graph/nodes.py`：`_audit_skill` helper；在 5 处 `skills.execute` 后追加 `skill_call` 审计
- `backend/tests/agent/test_audit_post_validation.py`：审计条目断言更新（skill_call 7 条 + 字段校验）
- `frontend/src/components/analysis/DataQualityNotice.vue`：`auditRowTitle`/skill_call 元数据行/摘要文案
- README / 测试/开发报告：阶段 15 说明；截图 01–10 与 19 刷新
