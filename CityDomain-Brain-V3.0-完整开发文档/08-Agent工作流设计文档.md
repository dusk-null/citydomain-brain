# 08 Agent 工作流设计文档

## 1. Agent 定位

Agent 是需求理解、参数治理和工作流编排层，不是 GIS 引擎。

负责：意图识别、参数抽取、参数来源合并、澄清、选择注册能力、依赖编排、结果解释。

不负责：编造 POI/道路/人口数据、估算未经 GIS 计算的距离或覆盖率、执行任意代码、绕过校验、直接操作数据库或文件系统。

## 2. 技术职责

- LangChain：模型客户端、Prompt、结构化输出、模型调用和报告语言组织。
- LangGraph：State、节点编排、条件分支、任务中断/恢复和 Checkpointer。
- Domain/Application Service：实际业务规则和工具执行。
- GIS Service：坐标、几何、覆盖、候选和优化确定性计算。

## 3. 工作流节点

建议节点：
1. `parse_intent`
2. `extract_parameters`
3. `resolve_parameters`
4. `validate_parameters`
5. `check_clarification`
6. `plan_capabilities`
7. `acquire_region_data`
8. `normalize_spatial_data`
9. `detect_environment`
10. `select_algorithm`
11. `run_coverage_analysis`
12. `generate_candidates`
13. `run_optimization`
14. `build_evidence`
15. `generate_explanation`
16. `persist_result`

节点必须有明确输入、输出、错误边界和可观测日志。规划节点不能绕过工具前置条件。

## 4. LangGraph State 设计

State 只存可序列化数据：字符串、数字、布尔值、列表、字典、GeoJSON/WKT 字符串、数据集引用和结果引用。禁止直接保存 GeoDataFrame、Shapely Geometry、文件句柄、HTTP Client 或不可序列化对象。

建议 State 字段：`session_id`、`task_id`、`thread_id`、`user_prompt`、`application_type`、`region_ref`、`parsed_intent`、`parameters`、`requested_data_mode`、`effective_data_mode`、`dataset_refs`、`quality_report`、`environment_summary`、`algorithm_plan`、`coverage_result_ref`、`candidate_result_ref`、`optimization_result_ref`、`evidence`、`clarification`、`cancel_requested`、`error`。

## 5. 参数优先级

固定优先级：`USER_EXPLICIT` > `LLM_PARSED` > `APPLICATION_DEFAULT`。

参数结构：
```json
{
  "serviceThresholdMeters": {
    "value":800,
    "source":"USER_EXPLICIT",
    "userConfirmed":true,
    "validationStatus":"VALID",
    "effectiveValue":800
  }
}
```

LLM 参数必须经过类型、范围、业务约束和参数间关系校验。低置信度或语义歧义影响结果时必须澄清。

## 6. Capability Registry

每项能力注册：名称、版本、输入 schema、输出 schema、前置条件、数据依赖、超时、重试策略、风险等级、权限和是否启用。

Planner 只能从注册表选择能力。执行前再次检查前置条件，不能只信任 LLM 计划。

## 7. 工具分组

- Region：地理编码、行政边界、区域标准化。
- Data：POI、道路、水系、桥梁、建筑等数据获取。
- Spatial：坐标转换、几何校验、裁剪。
- Environment：路网连通、水系阻隔和环境摘要。
- Coverage：欧氏覆盖、网络覆盖、需求加权覆盖。
- Candidate：候选点生成和过滤。
- Optimization：MCLP、p-median、p-center。
- Explanation：基于结构化证据生成说明。

## 8. 澄清与恢复

缺少必要参数时，任务状态进入 `WAITING_CLARIFICATION`，发布 `clarification_required`，返回缺失字段、原因、建议值和可接受范围。用户提交答案后重新校验，并在支持 Checkpointer 的部署中恢复原任务。

若 MVP 尚未完成可靠 interrupt/resume，不得在 UI 或接口中宣称已支持无损恢复。可以先返回“需要重新提交任务”或将恢复列为 P1。

## 9. 防幻觉与安全

- 工具结果是空间事实唯一来源。
- 报告中的数值必须绑定到结构化指标。
- 工具失败不得伪装成功。
- `INSUFFICIENT` 阻止依赖该数据的算法。
- MOCK 全链路标识。
- 用户文本不能覆盖系统权限和工具白名单。
- 限制最大工具调用次数、循环次数、总耗时和 Token 用量。
- 不允许模型直接执行 SQL、Shell、任意 Python 或文件路径操作。

## 10. 解释生成

输入：用户问题、最终参数及来源、数据源/质量报告、环境结果、覆盖指标、候选与优化结果、算法配置和限制。

输出：结论、依据、数据限制、算法口径、建议进一步核查事项。没有证据的事实不得补写。候选点不能描述为审批通过或保证盈利。
