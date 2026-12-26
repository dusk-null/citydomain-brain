"""基于结构化证据的确定性报告生成（零幻觉模板）。"""

from __future__ import annotations

from typing import Any

TEMPLATE_VERSION = "1.0.0"

_DATA_MODE_LABEL = {"REAL": "真实数据（REAL）", "MOCK": "模拟数据（MOCK）"}


def _fmt_money_like(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def build_report_bundle(evidence: dict[str, Any]) -> dict[str, Any]:
    region = evidence.get("region", {})
    application = evidence.get("applicationType", "PHARMACY")
    display_name = evidence.get("displayName", "空间分析")
    facility_label = str(evidence.get("facilityLabel") or "药店")
    params = evidence.get("parameters", {})
    metrics = evidence.get("metrics", {})
    coverage = metrics.get("coverage", {})
    demand = metrics.get("demandProxy", {})
    optimization = metrics.get("optimization", {})
    walking = metrics.get("walkingAccessibility", {}) or {}
    walking_mode = bool(optimization.get("analysisMode") == "WALKING_NETWORK" and walking.get("available"))
    walking_selected = walking.get("selectedEvaluation") or {}
    what_if = metrics.get("whatIf", []) or []
    environment = evidence.get("environment", {})
    quality = evidence.get("quality", {})
    data_mode = evidence.get("dataMode", {})
    effective_mode = data_mode.get("effectiveDataMode")
    requested_mode = data_mode.get("requestedDataMode")
    is_mock = effective_mode == "MOCK"
    limitations = evidence.get("limitations", []) or []
    selected_ids = evidence.get("selectedCandidateIds", []) or []

    region_name = region.get("name") or "选定分析区域"
    area_km2 = coverage.get("regionAreaSquareMeters", region.get("areaSquareMeters", 0.0)) / 1_000_000.0
    threshold = coverage.get("thresholdMeters", params.get("serviceThresholdMeters", {}).get("effectiveValue", 0.0))
    ratio = coverage.get("areaCoverageRatio", 0.0)
    covered_km2 = coverage.get("coveredAreaSquareMeters", 0.0) / 1_000_000.0
    uncovered_km2 = coverage.get("uncoveredAreaSquareMeters", 0.0) / 1_000_000.0
    facility_count = coverage.get("facilityCount", 0)
    k = params.get("newFacilityCount", {}).get("effectiveValue")
    suggested_count = int(evidence.get("suggestedFacilityCount", k or 0) or 0)
    candidate_count = int(evidence.get("candidateCount", 0) or 0)
    coverage_only = bool(evidence.get("coverageOnly")) or k == 0
    baseline_ratio = demand.get("baselineCoverageRatio", 0.0)
    total_weight = demand.get("totalDemandWeight", 0.0)
    opt_status = optimization.get("status", "UNKNOWN")
    selected_count = len(selected_ids)
    objective = float(optimization.get("objectiveValue", 0.0) or 0.0)
    has_solution = bool(optimization.get("hasSolution"))
    after_ratio = baseline_ratio
    if has_solution and total_weight > 0:
        after_ratio = min(1.0, (demand.get("baselineCoveredWeight", 0.0) + objective) / total_weight)
    if walking_mode and walking_selected:
        after_ratio = float(walking_selected.get("afterCoverageRatio", after_ratio) or 0.0)

    mode_prefix = ""
    if is_mock:
        mode_prefix = "【模拟数据 MOCK】本次结果基于程序生成的模拟数据，仅用于演示，不代表任何真实地理事实或真实人口分布。"
    elif effective_mode == "REAL":
        mode_prefix = ""

    summary_parts: list[str] = []
    if mode_prefix:
        summary_parts.append(mode_prefix)
    summary_parts.append(
        f"在“{region_name}”区域（约 {area_km2:.2f} km²）内共识别 {facility_count} 家{facility_label}；"
        f"以 {threshold:g} 米欧氏距离为服务半径，面积覆盖率为 {_pct(ratio)}"
        f"（覆盖 {covered_km2:.2f} km²，未覆盖 {uncovered_km2:.2f} km²）。"
    )
    summary_parts.append(f"需求代理覆盖基线为 {_pct(baseline_ratio)}（{demand.get('basisLabel', '代理需求网格')}，非真实人口口径）。")
    if walking_mode:
        summary_parts.append(
            f"真实 OSM 步行路网基线覆盖率为 {_pct(float(walking.get('baselineNetworkCoverageRatio', 0.0) or 0.0))}，"
            f"平均路网出行距离 {walking.get('baselineTravel', {}).get('meanMeters')} 米，"
            f"最差路网出行距离 {walking.get('baselineTravel', {}).get('worstMeters')} 米（需求代理权重、边吸附、路网阻抗估算：含过街等待/台阶/路面/坡度(OSM 标签或 DEM)折算，可选车行路况代理）。"
        )
    if coverage_only:
        summary_parts.append("本次仅分析现状覆盖（newFacilityCount=0），未启用候选点生成、单点评分与 MCLP 组合优化，不提供选址推荐。")
    elif has_solution and walking_mode:
        summary_parts.append(
            f"在新增不超过 {k} 家{facility_label}预算下，真实步行路网分层多目标模型状态 {opt_status}，实际选出 {selected_count} 个："
            f"{'、'.join(selected_ids) if selected_ids else '无'}；路网覆盖代理权重由 {walking.get('baselineCoveredWeight', 0.0):.2f} "
            f"提升到 {walking_selected.get('afterCoveredWeight', 0.0):.2f}，路网覆盖率由 "
            f"{_pct(float(walking.get('baselineNetworkCoverageRatio', 0.0) or 0.0))} 提升到 {_pct(float(walking_selected.get('afterCoverageRatio', 0.0) or 0.0))}；"
            f"平均出行距离改善 {walking_selected.get('meanTravelImprovementMeters')} 米，最差出行距离改善 {walking_selected.get('worstTravelImprovementMeters')} 米。"
        )
    elif has_solution:
        summary_parts.append(
            f"在新增不超过 {k} 家{facility_label}的预算下，MCLP 组合优化状态 {opt_status}，从候选点中选出 {selected_count} 个："
            f"{'、'.join(selected_ids) if selected_ids else '无'}；预计新增覆盖代理需求权重 {objective:.2f}，"
            f"需求代理覆盖率由 {_pct(baseline_ratio)} 提升至 {_pct(after_ratio)}。"
        )
    elif opt_status == "NO_UNMET_DEMAND":
        if walking_mode:
            summary_parts.append(
                f"真实步行路网现状覆盖与出行指标已充分（路网覆盖率 {_pct(float(walking.get('baselineNetworkCoverageRatio', 0.0) or 0.0))}），"
                f"没有可改善的候选收益；业务建议新增数量为 {suggested_count} 家，候选点 {candidate_count} 个，实际选中0个。"
                "本次不提供新增选址推荐；候选点与需求均为代理估计，不是真实人口或正式建设结论。"
            )
        else:
            summary_parts.append(
                f"现状面积与需求代理覆盖已充分，无尚未满足的新增覆盖需求（欧氏降级模式）；请求新增预算 {k} 家，"
                f"业务建议新增数量为 {suggested_count} 家，候选点池 {candidate_count} 个，MCLP 状态 {opt_status}，实际选中0个"
                f"（selectionShortfall={max(0, int(k or 0) - selected_count)}）。"
                "候选点池仅供诊断，不代表推荐选址；本次不提供新增选址推荐，请求预算不应被解读为已验证的建设需求。"
            )
    else:
        summary_parts.append(f"MCLP 组合优化未得到可行解（状态：{opt_status}）。候选点列表仅按单点评分排序，不代表组合最优，不应直接作为选址方案。")
    summary = "".join(summary_parts)

    # ------------------------------------------------------------------ sections
    sections: list[dict[str, Any]] = []

    data_section: list[str] = []
    data_section.append(f"申请数据模式：{requested_mode}；实际生效数据模式：{effective_mode}。")
    if is_mock:
        data_section.append(f"当前使用显式模拟数据（MOCK）：{facility_label}、道路、水系、桥梁均为程序生成的演示数据，不能用于现实决策。")
    provider_counts: dict[str, int] = {}
    for ds in evidence.get("datasets", []) or []:
        provider_counts[ds.get("provider", "?")] = provider_counts.get(ds.get("provider", "?"), 0) + int(ds.get("featureCount", 0) or 0)
    data_section.append("数据集（裁剪后要素数）：" + "；".join(f"{k2}（{v}）" for k2, v in provider_counts.items()) + "。")
    provenance_items = (quality.get("provenance") if isinstance(quality, dict) else None) or []
    if not provenance_items:
        for ds in evidence.get("datasets", []) or []:
            meta = ds.get("meta") if isinstance(ds.get("meta"), dict) else {}
            prov = meta.get("provenance") if isinstance(meta.get("provenance"), dict) else {}
            if prov:
                provenance_items.append({"provider": ds.get("provider"), "datasetType": ds.get("datasetType"), **prov})
    if provenance_items:
        data_section.append("数据来源与获取状态（provenance，来自真实数据集元数据）：")
        for item in provenance_items:
            line = (
                f"- {item.get('provider')}/{item.get('datasetType')}：source={item.get('dataSource')}，"
                f"method={item.get('retrievalMethod')}，status={item.get('retrievalStatus')}，"
                f"fetchedAt={item.get('fetchedAt') or '未记录'}，completeness={item.get('completeness')}，"
                f"approximate={bool(item.get('approximate'))}"
            )
            if item.get("degradationReason"):
                line += f"；degradationReason={item.get('degradationReason')}"
            data_section.append(line + "。")
    data_section.append(f"坐标口径：来源坐标体系见表；内部统一为 WGS84（EPSG:4326，GeoJSON [经度, 纬度]）；米制计算使用 {coverage.get('metricCrs', region.get('metricCrs', 'UTM'))}。")
    data_section.append(
        f"区域来源：{region.get('source', 'USER')}（源坐标体系 {region.get('sourceCoordinateSystem', 'WGS84')}），"
        f"区域类型 {region.get('regionType', '')}，几何类型 {region.get('geometryType', '')}；"
        f"面积 {area_km2:.2f} km²。"
    )
    for item in region.get("transformationApplied", []) or []:
        data_section.append(f"转换链：{item}")
    for item in region.get("repairOperations", []) or []:
        data_section.append(f"几何修复记录：{item}")
    sections.append({"heading": "一、分析范围与数据来源", "paragraphs": data_section})

    coverage_section = [
        f"覆盖方法：{coverage.get('method', '')}（算法 {coverage.get('algorithmName', '')} v{coverage.get('algorithmVersion', '')}）。",
        f"指标口径：面积覆盖率 = 覆盖区面积 / 分析区域面积。分子 {coverage.get('coveredAreaSquareMeters', 0):,.2f} m²，"
        f"分母 {coverage.get('regionAreaSquareMeters', 0):,.2f} m²，服务阈值 {threshold:g} 米。",
        "距离类型：欧氏距离（EUCLIDEAN）。覆盖区为每家既有设施服务半径缓冲区的并集，裁剪到分析区域；未覆盖区为区域与覆盖区之差。",
        f"现状：{facility_count} 家{facility_label}；面积覆盖率 {_pct(ratio)}；未覆盖面积 {uncovered_km2:.2f} km²。",
        (
            "重要限制：欧氏面积覆盖率与步行路网覆盖率分母/距离口径不同，不能混用；"
            + ("本次主优化使用真实步行道路网络口径（边吸附、路网阻抗短路含过街等待/台阶/路面/坡度(OSM 标签或 DEM)折算与可选车行路况代理），不是实时步行导航；面积覆盖率仍仅作现状面积参照。"
               if walking_mode else "本次主优化显式降级为欧氏距离模式；欧氏距离缓冲不等于真实道路可达性、步行时间或实际消费行为。")
        ),
    ]
    if environment:
        coverage_section.append("环境摘要：" + str(environment.get("summary", "")))
        if environment.get("networkSummary"):
            coverage_section.append("路网诊断：" + str(environment.get("networkSummary")))
        coverage_section.append("说明：" + str(environment.get("networkCoverageNote", "网络覆盖未启用")))
    sections.append({"heading": "二、覆盖现状与环境摘要", "paragraphs": coverage_section})

    candidate_section: list[str] = []
    candidate_section.append(
        f"需求代理：{demand.get('basisLabel', '')}；网格点 {demand.get('demandPointCount', 0)} 个，间距约 {demand.get('spacingMeters', 0):.0f} 米，"
        f"权重合计 {total_weight:.2f}；既有服务已覆盖权重 {demand.get('baselineCoveredWeight', 0):.2f}（{_pct(baseline_ratio)}）。"
        "需求为代理估计，不是真实人口数据。"
    )
    scoring = evidence.get("scoring", {})
    top_candidates = evidence.get("topCandidates", []) or []
    if coverage_only:
        candidate_section.append(
            "仅分析现状（newFacilityCount=0）：本次未生成候选点，未启用单点评分与 MCLP 组合优化，不提供候选点或选址建议。"
            "如需选址推荐，请将新增设施数量调整为 1–12 家后重新分析。"
        )
    else:
        if scoring:
            candidate_section.append(
                f"单点评分：权重版本 {scoring.get('version', '')}；原始权重 {scoring.get('weightsOriginal', {})}；"
                f"实际应用权重 {scoring.get('weightsApplied', {})}；不可用维度 {scoring.get('unavailableDimensions', []) or '无'}。"
                "单点评分只评价候选点自身，不等于组合最优。"
            )
        if top_candidates:
            candidate_section.append("单点评分前几名：" + "；".join(f"第{c.get('rank')}名 {c.get('candidateId')}（评分 {c.get('score')}）" for c in top_candidates) + "。")
        if has_solution and walking_mode:
            ev = walking_selected
            candidate_section.append(
                f"真实步行路网多目标模型（设施预算 k={k}）：状态 {opt_status}，实际选中：{'、'.join(selected_ids) or '无'}。"
                f"路网覆盖率 {_pct(float(walking.get('baselineNetworkCoverageRatio', 0.0) or 0.0))} → {_pct(float(ev.get('afterCoverageRatio', 0.0) or 0.0))}，"
                f"平均出行距离 {ev.get('baselineMeanTravelMeters')} → {ev.get('afterMeanTravelMeters')} 米，"
                f"最差出行距离 {ev.get('baselineWorstTravelMeters')} → {ev.get('afterWorstTravelMeters')} 米，"
                f"与既有服务重叠比例 {ev.get('overlapWithExistingRatio')}。"
            )
            candidate_section.append(
                "分层目标顺序：1) 最大化增量路网覆盖代理权重；2) 保持覆盖最优下最小化加权平均出行距离（p-Median 代理）；"
                "3) 保持覆盖与平均距离不劣化下最小化最差出行距离（p-Center）；4) 保持前三者不劣化下最小化选中候选之间的共同需求覆盖（服务重叠）。"
                "不设置任意固定候选间距阈值；候选为道路边潜在空间位置，不是可建设用地。"
            )
            if int(walking.get("candidateCount", 0) or 0) < int(k or 0):
                candidate_section.append(f"可用候选点只有 {walking.get('candidateCount')} 个，少于请求预算 {k}；系统只从真实可用候选点求解，未伪造第 {k} 个候选。")
            if selected_count < int(k or 0):
                candidate_section.append(f"实际选中 {selected_count} 个，少于请求预算 {k} 个：可能是候选不足，或分层目标下额外设施没有边际收益；不伪造推荐点。")
        elif has_solution:
            candidate_section.append(
                f"MCLP 组合优化（欧氏距离降级模式，设施预算 k={k}）：状态 {opt_status}，"
                f"目标值 {optimization.get('objectiveValue')} （新增覆盖的代理需求权重），"
                f"选中候选点：{'、'.join(selected_ids) or '无'}。"
            )
            candidate_section.append(f"组合优化目标：最大化尚未被既有{facility_label}覆盖的代理需求权重；约束：最多选择 k 个候选点，需求点仅在被至少一个选中候选点覆盖时计入。")
        else:
            candidate_section.append(
                f"组合优化状态：{opt_status}（未获得可行解）。候选列表仅为单点评分排序：{'、'.join(c.get('candidateId') for c in top_candidates[:5])}，不得称为组合最优或直接作为推荐方案。"
            )
        for c in top_candidates[:5]:
            reasons = "；".join(c.get("reasons", [])[:3])
            candidate_section.append(
                f"{c.get('candidateId')}：评分 {c.get('score')}；"
                f"若单独新增可新增覆盖代理需求权重 {c.get('estimatedNewDemandWeight')}。理由：{reasons}。"
            )
    sections.append({"heading": "三、候选点与选址建议（单点评分 vs 组合优化）", "paragraphs": candidate_section})

    whatif_section: list[str] = []
    if coverage_only:
        whatif_section.append("本次仅分析现状（newFacilityCount=0），未启用候选点、单点评分与组合优化，因此不生成 What-if 方案比较。")
    elif what_if:
        whatif_section.append(
            "同一数据快照、同一需求代理网格、同一候选集、同一服务半径与参数口径下，不同新增设施数量的模型模拟结果如下"
            + ("（真实步行路网分层多目标口径；不是等权综合分数，不代表真实人口或未来收益）：" if walking_mode else "（MCLP 欧氏降级口径；仅比较代理需求覆盖权重）：")
        )
        for s in what_if:
            if s.get("hasSolution"):
                improvement = s.get("improvement", 0.0)
                whatif_section.append(
                    f"新增 {s.get('facilityCount')} 家：状态 {s.get('status')}，选中 {', '.join(s.get('selectedCandidateIds', [])) or '无'}；"
                    + (
                        f"路网覆盖率 {_pct(s.get('coverageRatioBefore', 0))} → {_pct(s.get('coverageRatioAfter', 0))}"
                        f"（{improvement * 100:+.1f} 个百分点），平均出行距离 {s.get('meanTravelBeforeMeters')} → {s.get('meanTravelAfterMeters')} 米，"
                        f"最差出行距离 {s.get('worstTravelBeforeMeters')} → {s.get('worstTravelAfterMeters')} 米，"
                        f"新增覆盖权重 {s.get('newlyCoveredWeight', 0):.2f}，与既有服务重叠 {s.get('overlapWithExistingRatio')}。"
                        if walking_mode
                        else f"需求代理覆盖率 {_pct(s.get('coverageRatioBefore', 0))} → {_pct(s.get('coverageRatioAfter', 0))}"
                        f"（{improvement * 100:+.1f} 个百分点），新增覆盖权重 {s.get('newlyCoveredWeight', 0):.2f}。"
                    )
                )
            else:
                whatif_section.append(f"新增 {s.get('facilityCount')} 家：状态 {s.get('status')}，未获得可行解，不能给出覆盖变化结论。")
        whatif_section.append("What-if 为确定性模型假设下的对比，不是对未来真实结果的保证。")
    else:
        whatif_section.append("本次任务没有可用的 What-if 方案比较结果（例如没有候选点或未求解）。")
    sections.append({"heading": "四、方案比较（What-if）", "paragraphs": whatif_section})

    algorithms = evidence.get("algorithms", []) or []
    algo_lines = []
    for alg in algorithms:
        algo_lines.append(f"{alg.get('role', '')}：{alg.get('name', '')} v{alg.get('version', '')}，配置 {alg.get('config', {})}")
    quality_lines = [
        f"数据质量总体状态：{quality.get('overallStatus', 'UNKNOWN')}；数据模式：{_effective_label(effective_mode)}" + ("（模拟数据，仅供演示）" if is_mock else "") + "。",
    ]
    if quality.get("warnings"):
        quality_lines.append("数据质量警告：" + "；".join(quality.get("warnings", [])[:20]))
    for ds in evidence.get("datasets", []) or []:
        quality_lines.append(
            f"数据集 {ds.get('datasetId')}：provider={ds.get('provider')}，dataMode={ds.get('dataMode')}，"
            f"要素数={ds.get('featureCount')}，源坐标={ds.get('sourceCoordinateSystem')}，内部={ds.get('internalCrs')}，"
            f"质量={ds.get('qualityStatus')}，转换={ds.get('transformationApplied')}。"
        )
    licenses = []
    for ds in evidence.get("datasets", []) or []:
        lic = ds.get("licenseMetadata") or {}
        item = f"{ds.get('provider')}：{lic.get('name', '')}，署名：{lic.get('attribution', '')}"
        if item not in licenses:
            licenses.append(item)
    quality_lines.append("数据许可与署名：" + "；".join(licenses) + "。")
    sections.append({"heading": "五、算法口径、数据质量与许可", "paragraphs": quality_lines + algo_lines})

    sections.append({"heading": "六、限制与进一步核查事项", "paragraphs": [f"{i + 1}. {lim}" for i, lim in enumerate(limitations)]})

    markdown_lines = [f"# {display_name}报告", "", summary, ""]
    for section in sections:
        markdown_lines.append(f"## {section['heading']}")
        markdown_lines.extend(section["paragraphs"])
        markdown_lines.append("")
    # Markdown 列表格式化
    markdown = "\n".join(markdown_lines)

    return {
        "summary": summary,
        "report": {
            "title": f"{display_name}报告",
            "applicationType": application,
            "templateVersion": TEMPLATE_VERSION,
            "summary": summary,
            "sections": sections,
            "markdown": markdown,
        },
    }


def _effective_label(mode: str | None) -> str:
    return _DATA_MODE_LABEL.get(mode or "", str(mode))
