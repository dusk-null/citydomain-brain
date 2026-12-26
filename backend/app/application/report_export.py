"""分析报告导出：统一 Markdown 源内容，并生成 Word(.docx) 与 PDF。

- 所有格式都从同一份 Markdown 报告渲染（与 Agent 工具 export_analysis_report 内容一致）；
- Word 使用 python-docx；PDF 使用 reportlab + 内置中文 CID 字体（STSong-Light），不依赖本机字体文件；
- 导出只读任务结果，不重算 GIS，不修改任务状态；结果未就绪由 TaskService 抛 RESULT_NOT_READY。
"""

from __future__ import annotations

import io
import json
import re
from typing import Any
from xml.sax.saxutils import escape

from app.core.exceptions import AppError

SUPPORTED_EXPORT_FORMATS: tuple[str, ...] = ("md", "markdown", "docx", "pdf", "json")

_FORMAT_ALIASES = {
    "md": "md",
    "markdown": "md",
    "docx": "docx",
    "word": "docx",
    "pdf": "pdf",
    "json": "json",
}
_MEDIA_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
    "json": "application/json; charset=utf-8",
}


def normalize_format(value: str | None) -> str:
    key = str(value or "md").strip().lower().lstrip(".")
    normalized = _FORMAT_ALIASES.get(key)
    if normalized is None:
        raise AppError(
            "EXPORT_FORMAT_INVALID",
            f"不支持的导出格式：{value}；支持 md / docx / pdf / json",
            {"format": value, "supported": ["md", "docx", "pdf", "json"]},
            status_code=422,
        )
    return normalized


def _effective_mode(result: dict[str, Any]) -> str:
    data_mode = result.get("dataMode") if isinstance(result.get("dataMode"), dict) else {}
    return str(data_mode.get("effectiveDataMode") or data_mode.get("requestedDataMode") or "")


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "未提供"


def _number(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return "未提供"


def _render_overview(task: Any, result: dict[str, Any], *, region_name: str, effective_mode: str, status_text: str) -> list[str]:
    task_id = str(getattr(task, "taskId", None) or result.get("taskId") or "")
    region = result.get("region") or {}
    return [
        "# 城域智脑分析报告",
        "",
        f"- 任务 ID：{task_id}",
        f"- 生成时间：{result.get('generatedAt') or ''}",
        f"- 任务状态：{status_text or '未提供'}",
        f"- 应用：{result.get('displayName') or result.get('applicationType') or ''}",
        f"- 区域：{region_name}（区域 ID {region.get('regionId') or getattr(task, 'regionId', '')}）",
        f"- 数据模式：{effective_mode or '未提供'}",
        f"- 数据质量：{(result.get('dataQuality') or {}).get('overallStatus', '未提供')}",
        "",
        "## 摘要",
        str(result.get("summary") or ""),
        "",
    ]


def _render_key_metrics(result: dict[str, Any]) -> list[str]:
    metrics = result.get("metrics") or {}
    coverage = metrics.get("coverage") or {}
    demand = metrics.get("demandProxy") or {}
    walking = metrics.get("walkingAccessibility") or {}
    walking_selected = walking.get("selectedEvaluation") or {}
    optimization = result.get("optimization") or metrics.get("optimization") or {}
    requested_count = result.get("parameters", {}).get("newFacilityCount", {}) or {}
    baseline_travel = walking.get("baselineTravel") or {}
    lines = [
        "## 关键指标",
        (
            f"- 面积覆盖率（欧氏缓冲）：{_pct(coverage.get('areaCoverageRatio'))}；"
            f"覆盖 {_number(coverage.get('coveredAreaSquareMeters'))} m² / "
            f"区域 {_number(coverage.get('regionAreaSquareMeters'))} m²；"
            f"未覆盖 {_number(coverage.get('uncoveredAreaSquareMeters'))} m²。"
        ),
        f"- 现有设施数量：{coverage.get('facilityCount', 0)} 家；服务半径：{_number(coverage.get('thresholdMeters'), 0)} 米。",
        f"- 需求代理基线覆盖率：{_pct(demand.get('baselineCoverageRatio'))}；代理网格点 {demand.get('demandPointCount', 0)} 个；需求为代理估计，不代表真实人口。",
    ]
    if walking.get("available"):
        lines += [
            (
                f"- 真实步行路网基线覆盖率：{_pct(walking.get('baselineNetworkCoverageRatio'))}；"
                f"基线平均路网出行距离 {_number(baseline_travel.get('meanMeters'))} 米，"
                f"最差 {_number(baseline_travel.get('worstMeters'))} 米；路网阻抗估算不是实时导航。"
            ),
            (
                f"- 步行路网推荐结果：状态 {optimization.get('status')}；实际选中 "
                f"{result.get('selectedFacilityCount', len(result.get('selectedCandidateIds') or []))} 个"
                f"（{', '.join(result.get('selectedCandidateIds') or []) or '无'}）。"
            ),
        ]
        if walking_selected:
            lines += [
                (
                    f"- 推荐方案路网覆盖率 {_pct(walking_selected.get('afterCoverageRatio'))}"
                    f"（较基线 {_pct(walking_selected.get('coverageImprovement'))} 变化）；"
                    f"平均出行距离 {_number(walking_selected.get('baselineMeanTravelMeters'))} → "
                    f"{_number(walking_selected.get('afterMeanTravelMeters'))} 米，"
                    f"改善 {_number(walking_selected.get('meanTravelImprovementMeters'))} 米；"
                    f"最差 {_number(walking_selected.get('baselineWorstTravelMeters'))} → "
                    f"{_number(walking_selected.get('afterWorstTravelMeters'))} 米，"
                    f"改善 {_number(walking_selected.get('worstTravelImprovementMeters'))} 米。"
                ),
            ]
    else:
        lines.append(f"- 真实步行路网：未启用（{walking.get('status') or '不可用'}）；主模型为 {optimization.get('analysisMode') or 'EUCLIDEAN_FALLBACK'}。")
    lines += [
        f"- 新增数量参数（请求/自动）：{requested_count.get('effectiveValue', requested_count.get('value', '未提供'))} 家（来源 {requested_count.get('source', '未提供')}）。",
        f"- 业务建议新增数量：{result.get('suggestedFacilityCount', 0)} 家（来源 {result.get('suggestedFacilityCountSource') or '未提供'}）。",
        f"- 候选点：候选池 {result.get('candidateCount', 0)} 个；实际选中 {result.get('selectedFacilityCount', 0)} 个；实际选中 ID：{', '.join(result.get('selectedCandidateIds') or []) or '无'}。",
        f"- 业务建议说明：{result.get('suggestedFacilityCountRationale') or '未提供'}",
    ]
    return lines


def _render_parameter_details(result: dict[str, Any]) -> list[str]:
    lines = ["", "## 参数明细"]
    parameter_catalog = {
        str(item.get("name")): item
        for item in (result.get("parameterCatalog") or [])
        if isinstance(item, dict) and item.get("name")
    }
    for name, item in (result.get("parameters") or {}).items():
        if not isinstance(item, dict):
            continue
        spec = parameter_catalog.get(str(name)) or {}
        label = str(spec.get("label") or spec.get("title") or name)
        explanation = str(spec.get("description") or "").strip()
        source = str(item.get("source") or "")
        source_note = {
            "USER_EXPLICIT": "用户明确指定",
            "LLM_PARSED": "自然语言解析",
            "AUTO_ESTIMATED": "系统自动评估（算法输入，不等于业务建议）",
            "APPLICATION_DEFAULT": "行业默认值",
        }.get(source, source)
        lines.append(
            f"- {label}（{name}）：{item.get('effectiveValue', item.get('value'))}{(' ' + str(spec.get('unit'))) if spec.get('unit') else ''}；"
            f"来源：{source_note}；校验：{item.get('validationStatus', '')}"
            + (f"；说明：{explanation}" if explanation else "")
        )
    return lines


def _render_report_sections(result: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    optimization = result.get("optimization") or (result.get("metrics") or {}).get("optimization") or {}
    report = result.get("report") if isinstance(result.get("report"), dict) else {}
    sections = report.get("sections") if isinstance(report.get("sections"), list) else []
    if sections:
        for section in sections:
            if not isinstance(section, dict):
                continue
            lines += ["", f"## {section.get('heading') or '分析章节'}"]
            for paragraph in section.get("paragraphs") or []:
                lines.append(f"- {paragraph}")
    else:
        lines += ["", "## 其他指标"]
        lines.append(f"- 欧氏/组合优化：状态 {optimization.get('status')}，目标值 {optimization.get('objectiveValue')}。")
    return lines


def _render_limitations(result: dict[str, Any]) -> list[str]:
    limitations = result.get("limitations") or []
    if limitations:
        return ["", "## 限制与披露"] + [f"- {item}" for item in limitations]
    return []


def _render_candidate_appendix(candidates: dict[str, Any] | None) -> list[str]:
    lines: list[str] = []
    candidate_items = (candidates or {}).get("items") if isinstance(candidates, dict) else None
    if isinstance(candidate_items, list) and candidate_items:
        lines += ["", "## 附录：候选点全量清单（WGS84）"]
        ordered = sorted(
            candidate_items,
            key=lambda c: (
                0 if c.get("selectedByOptimization") else 1,
                c.get("optimizationRank") if c.get("optimizationRank") is not None else 999999,
                int(c.get("rank") or 999999),
                int(c.get("candidateIndex") or 0),
            ),
        )
        for c in ordered:
            if not isinstance(c, dict):
                continue
            selected = "已选中" if c.get("selectedByOptimization") else "未选中"
            reasons = "；".join(str(r) for r in (c.get("reasons") or [])[:3])
            lines.append(
                f"- {c.get('candidateId')}（{selected}）：坐标 [{_number(c.get('longitude'), 7)}, {_number(c.get('latitude'), 7)}]；"
                f"单点评分 {c.get('score')}（第 {c.get('rank')} 名）；优化序号 {c.get('optimizationRank') if c.get('optimizationRank') is not None else '—'}；"
                f"单独新增覆盖代理需求权重 {c.get('estimatedNewDemandWeight')}；候选来源 {c.get('generationSource') or '—'}；"
                f"最近既有药店 {c.get('nearestExistingDistanceMeters') if c.get('nearestExistingDistanceMeters') is not None else '—'} m"
                + (f"；理由：{reasons}" if reasons else "")
            )
        lines.append("- 候选点是待实地核查的潜在空间位置，不是可建设用地；不得把候选清单直接当作推荐方案。")
    else:
        lines += ["", "## 附录：候选点全量清单", "- 本任务没有候选点明细（可能是仅分析现状、候选未生成或结果未就绪）。"]
    return lines


def render_markdown(task: Any, result: dict[str, Any], candidates: dict[str, Any] | None = None) -> str:
    """把任务与结果渲染为完整 Markdown 报告（Markdown / Word / PDF 共用）。

    报告正文使用后端确定性 report_builder 产出的完整章节；导出器按关键指标、
    参数明细、报告章节、限制与候选点附录分块渲染。
    """
    region = result.get("region") or {}
    region_name = region.get("name") or region.get("formattedAddress") or getattr(task, "regionId", "")
    status = getattr(task, "status", None)
    status_text = getattr(status, "value", status) or ""
    lines = _render_overview(
        task,
        result,
        region_name=region_name,
        effective_mode=_effective_mode(result),
        status_text=status_text,
    )
    lines += _render_key_metrics(result)
    lines += _render_parameter_details(result)
    lines += _render_report_sections(result)
    lines += _render_limitations(result)
    lines += _render_candidate_appendix(candidates)
    return "\n".join(lines) + "\n"


def _markdown_blocks(markdown: str) -> list[tuple[str, str]]:
    """把 render_markdown 输出解析为 (kind, text)：title/h1/h2/bullet/paragraph。"""
    blocks: list[tuple[str, str]] = []
    for raw in (markdown or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("# "):
            blocks.append(("title", line[2:].strip()))
        elif line.startswith("## "):
            blocks.append(("h2", line[3:].strip()))
        elif line.startswith("### "):
            blocks.append(("h3", line[4:].strip()))
        elif line.startswith("- "):
            blocks.append(("bullet", line[2:].strip()))
        else:
            blocks.append(("paragraph", line))
    return blocks


def _set_cjk_font(style: Any, font_name: str = "Microsoft YaHei") -> None:
    """给 Word 样式同时设置西文与东亚字体（无该字体时由 Word 自动替换）。"""
    from docx.oxml.ns import qn

    try:
        style.font.name = font_name
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = rpr.makeelement(qn("w:rFonts"), {})
            rpr.append(rfonts)
        rfonts.set(qn("w:eastAsia"), font_name)
    except Exception:  # noqa: BLE001 - 字体设置只是美化，失败不影响导出
        pass


def render_docx(markdown: str) -> bytes:
    """渲染 Word 文档（.docx）。依赖 python-docx。"""
    try:
        from docx import Document
        from docx.shared import Pt
    except Exception as exc:  # noqa: BLE001
        raise AppError("EXPORT_DEPENDENCY_MISSING", f"Word 导出依赖不可用：{type(exc).__name__}", status_code=500) from exc

    document = Document()
    normal = document.styles["Normal"]
    normal.font.size = Pt(10.5)
    _set_cjk_font(normal, "Microsoft YaHei")
    for style_name in ("Title", "Heading 1", "Heading 2"):
        try:
            _set_cjk_font(document.styles[style_name], "Microsoft YaHei")
        except KeyError:
            pass
    for kind, text in _markdown_blocks(markdown):
        if kind == "title":
            document.add_heading(text, level=0)
        elif kind == "h2":
            document.add_heading(text, level=1)
        elif kind == "h3":
            document.add_heading(text, level=2)
        elif kind == "bullet":
            document.add_paragraph(text, style="List Bullet")
        else:
            document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def render_pdf(markdown: str) -> bytes:
    """渲染 PDF（A4，中文内置 CID 字体，不依赖系统字体）。依赖 reportlab。"""
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except Exception as exc:  # noqa: BLE001
        raise AppError("EXPORT_DEPENDENCY_MISSING", f"PDF 导出依赖不可用：{type(exc).__name__}", status_code=500) from exc

    font_name = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    except Exception:  # noqa: BLE001 - 字体注册失败时退回 Helvetica（仅影响中文显示，不阻断下载）
        font_name = "Helvetica"
    styles = {
        "title": ParagraphStyle("CdbTitle", fontName=font_name, fontSize=18, leading=26, spaceAfter=8),
        "h2": ParagraphStyle("CdbH2", fontName=font_name, fontSize=13, leading=20, spaceBefore=10, spaceAfter=5),
        "h3": ParagraphStyle("CdbH3", fontName=font_name, fontSize=11.5, leading=18, spaceBefore=6, spaceAfter=3),
        "bullet": ParagraphStyle("CdbBullet", fontName=font_name, fontSize=9.5, leading=15, leftIndent=10, firstLineIndent=-6),
        "paragraph": ParagraphStyle("CdbBody", fontName=font_name, fontSize=9.5, leading=15, spaceAfter=2),
    }
    story: list[Any] = []
    for kind, text in _markdown_blocks(markdown):
        safe = escape(text)
        if kind == "title":
            story.append(Paragraph(safe, styles["title"]))
        elif kind == "h2":
            story.append(Paragraph(safe, styles["h2"]))
        elif kind == "h3":
            story.append(Paragraph(safe, styles["h3"]))
        elif kind == "bullet":
            story.append(Paragraph("• " + safe, styles["bullet"]))
        else:
            story.append(Paragraph(safe, styles["paragraph"]))
        if kind in ("title", "h2"):
            story.append(Spacer(1, 2))
    if not story:
        story.append(Paragraph("（空报告）", styles["paragraph"]))
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="城域智脑分析报告",
        author="CityDomain Brain",
    )
    doc.build(story)
    return buffer.getvalue()


def export_task_report(
    task: Any,
    result: dict[str, Any],
    fmt: str | None = "md",
    *,
    candidates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按格式生成报告，返回 {format, filename, contentType, content(bytes)}。

    JSON 是完整分析数据快照（任务、结果、候选点）；Markdown/Word/PDF 共用
    render_markdown，含关键指标、完整报告章节、参数明细与候选点清单。
    """
    normalized = normalize_format(fmt)
    task_id = str(getattr(task, "taskId", None) or result.get("taskId") or "task")
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", task_id) or "task"
    if normalized == "json":
        snapshot = dict(result)
        snapshot["task"] = task.api_dump() if hasattr(task, "api_dump") else {}
        snapshot["candidates"] = candidates or {}
        snapshot["exportInfo"] = {
            "schemaVersion": "citydomain-report-json/2",
            "format": "json",
            "includes": ["task", "result", "candidates", "report", "parameters", "metrics", "limitations"],
        }
        content = json.dumps(snapshot, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        ext = "json"
    else:
        markdown = render_markdown(task, result, candidates)
        if normalized == "md":
            content = markdown.encode("utf-8")
            ext = "md"
        elif normalized == "docx":
            content = render_docx(markdown)
            ext = "docx"
        else:
            content = render_pdf(markdown)
            ext = "pdf"
    return {
        "taskId": task_id,
        "format": normalized,
        "filename": f"{safe_id}-report.{ext}",
        "contentType": _MEDIA_TYPES[normalized],
        "content": content,
        "byteLength": len(content),
    }


__all__ = [
    "SUPPORTED_EXPORT_FORMATS",
    "_MEDIA_TYPES",
    "export_task_report",
    "normalize_format",
    "render_docx",
    "render_markdown",
    "render_pdf",
]
