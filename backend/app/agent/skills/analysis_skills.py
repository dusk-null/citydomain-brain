"""阶段 8 白名单地理/数据/解释 Skills（只做 schema 校验并调用 Application 服务）。

- 新增 7 个真正可独立执行的工具：map.locate_region、data.fetch_pharmacy_poi、
  data.fetch_roads、data.fetch_waterways、spatial.normalize、environment.detect、explanation.compose。
- 每个 handler 只调用 container.toolbox（AnalysisToolbox Application 服务）；不实现 GIS 算法。
- 这些工具尚未被对话图 Planner 自动编排；任务执行仍由既有 17 节点 TaskExecutor 运行。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.agent.skills.base import SkillDefinition, SkillInput
from app.agent.skills.registry import SkillRegistry


class LocateRegionInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)


class LocateRegionOutput(SkillInput):
    regionId: str
    name: str | None = None
    center: list[float]
    bbox: list[float]
    fit: bool = True
    internalCoordinateSystem: str
    displayCoordinateSystem: str
    note: str = ""


class FetchLayerInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)
    requestedDataMode: Literal["REAL", "MOCK", "AUTO"] | None = None
    applicationType: str = "PHARMACY"


class FetchLayerOutput(SkillInput):
    layer: str
    regionId: str
    applicationType: str
    requestedDataMode: str
    effectiveDataMode: str
    dataset: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    networkDiagnosticsReason: str | None = None
    fallback: dict[str, Any] | None = None
    timingsMs: float = 0.0
    cacheUsed: bool = False


class NormalizeDatasetsInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)
    datasets: dict[str, Any]


class NormalizeDatasetsOutput(SkillInput):
    regionId: str
    datasets: dict[str, Any]
    datasetKeys: list[str]
    featureCounts: dict[str, int]
    warnings: list[str] = Field(default_factory=list)


class CoverageEuclideanInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)
    pharmaciesDataset: dict[str, Any]
    thresholdMeters: float = Field(gt=0, le=5000)
    bufferResolution: int = Field(default=16, ge=4, le=64)
    includeGeometry: bool = False


class CoverageEuclideanOutput(SkillInput):
    regionId: str
    thresholdMeters: float
    facilityCount: int
    metricEpsg: int
    metrics: dict[str, Any]
    note: str = ""
    # includeGeometry=true 时返回（米制 CRS GeoJSON），仅供任务图重建 CoverageResult；默认省略
    coverageGeoJson: dict[str, Any] | None = None
    uncoveredGeoJson: dict[str, Any] | None = None
    regionGeoJson: dict[str, Any] | None = None
    bufferResolution: int | None = None
    facilityBufferCount: int | None = None
    metricBounds: list[float] | None = None


class CandidateGenerateInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)
    pharmaciesDataset: dict[str, Any]
    thresholdMeters: float = Field(gt=0, le=5000)
    newFacilityCount: int = Field(ge=0, le=12)
    roadsDataset: dict[str, Any] | None = None
    waterwaysDataset: dict[str, Any] | None = None
    demandAnchorsDataset: dict[str, Any] | None = None


class CandidateGenerateOutput(SkillInput):
    regionId: str
    thresholdMeters: float
    requestedFacilityCount: int
    demandPointCount: int
    demandGridBasis: str | None = None
    demandGridIsProxy: bool = True
    demandGridNotPopulation: bool = True
    candidateCount: int
    skipped: bool = False
    coverageOnly: bool = False
    selectedCandidateIds: list[str] = Field(default_factory=list)
    singlePointTopIds: list[str] = Field(default_factory=list)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    scoring: dict[str, Any] | None = None
    hardConstraints: dict[str, Any] | None = None
    baselineCoverageRatio: float | None = None
    warnings: list[str] = Field(default_factory=list)
    message: str | None = None
    note: str | None = None


class SolveMclpInput(SkillInput):
    weights: list[float] = Field(min_length=1, max_length=5000)
    covering: list[list[int]] = Field(min_length=1, max_length=5000)
    k: int = Field(ge=1, le=200)
    timeLimitSeconds: float | None = Field(default=None, gt=0, le=60)
    candidateCount: int | None = Field(default=None, ge=0, le=5000)


class SolveMclpOutput(SkillInput):
    solution: dict[str, Any]
    timeLimitSeconds: float


class DetectEnvironmentInput(SkillInput):
    regionId: str = Field(min_length=1, max_length=160)
    datasets: dict[str, Any]
    networkStats: dict[str, Any] | None = None
    networkDiagnosticsReason: str | None = None
    dataMode: str | None = None


class DetectEnvironmentOutput(SkillInput):
    regionId: str
    environment: dict[str, Any]
    dataMode: str


class ComposeExplanationInput(SkillInput):
    evidence: dict[str, Any]
    templateSummary: str | None = None


class ComposeExplanationOutput(SkillInput):
    templateSummary: str
    narration: str
    llmUsed: bool
    validation: str
    warning: str | None = None
    rejectedNumbers: list[str] = Field(default_factory=list)
    audit: dict[str, Any] = Field(default_factory=dict)


def _locate_region(payload: LocateRegionInput, container: Any) -> dict[str, Any]:
    return container.toolbox.locate_region(payload.regionId)


def _fetch_layer(payload: FetchLayerInput, container: Any, layer: str) -> dict[str, Any]:
    return container.toolbox.fetch_layer(
        payload.regionId,
        layer,
        requested_data_mode=payload.requestedDataMode,
        application_type=payload.applicationType,
    )


def _fetch_pharmacies(payload: FetchLayerInput, container: Any) -> dict[str, Any]:
    return _fetch_layer(payload, container, "pharmacies")


def _fetch_roads(payload: FetchLayerInput, container: Any) -> dict[str, Any]:
    return _fetch_layer(payload, container, "roads")


def _fetch_waterways(payload: FetchLayerInput, container: Any) -> dict[str, Any]:
    return _fetch_layer(payload, container, "waterways")


def _normalize(payload: NormalizeDatasetsInput, container: Any) -> dict[str, Any]:
    return container.toolbox.normalize_datasets(payload.regionId, payload.datasets)


def _coverage_euclidean(payload: CoverageEuclideanInput, container: Any) -> dict[str, Any]:
    return container.toolbox.coverage_euclidean(
        payload.regionId,
        payload.pharmaciesDataset,
        payload.thresholdMeters,
        buffer_resolution=payload.bufferResolution,
        include_geometry=payload.includeGeometry,
    )


def _generate_candidates(payload: CandidateGenerateInput, container: Any) -> dict[str, Any]:
    return container.toolbox.generate_candidates(
        payload.regionId,
        payload.pharmaciesDataset,
        payload.thresholdMeters,
        payload.newFacilityCount,
        roads_dataset=payload.roadsDataset,
        waterways_dataset=payload.waterwaysDataset,
        demand_anchors_dataset=payload.demandAnchorsDataset,
    )


def _solve_mclp(payload: SolveMclpInput, container: Any) -> dict[str, Any]:
    return container.toolbox.solve_mclp(
        payload.weights,
        payload.covering,
        payload.k,
        time_limit_seconds=payload.timeLimitSeconds,
        candidate_count=payload.candidateCount,
    )


def _detect_environment(payload: DetectEnvironmentInput, container: Any) -> dict[str, Any]:
    return container.toolbox.detect_environment(
        payload.regionId,
        payload.datasets,
        network_stats=payload.networkStats,
        network_diagnostics_reason=payload.networkDiagnosticsReason,
        data_mode=payload.dataMode,
    )


def _compose_explanation(payload: ComposeExplanationInput, container: Any) -> dict[str, Any]:
    return container.toolbox.compose_explanation(payload.evidence, payload.templateSummary)


def register_analysis_skills(registry: SkillRegistry) -> None:
    registry.register(
        SkillDefinition(
            name="map.locate_region",
            version="1.0.0",
            title="定位地图区域",
            description="按 regionId 读取已登记区域，返回中心点/bbox/fit 等地图定位参数（WGS84 内部坐标，不计算几何）。",
            input_model=LocateRegionInput,
            output_model=LocateRegionOutput,
            handler=_locate_region,
            data_dependencies=("region_store",),
            timeout_seconds=5.0,
            risk_level="LOW",
            permissions=("read:region_store",),
        )
    )
    for name, handler, title, desc, layer, timeout in (
        (
            "data.fetch_pharmacy_poi",
            _fetch_pharmacies,
            "获取药店 POI 数据",
            "调用 MapDataService.acquire 获取区域药店 POI（pharmacies 数据层），披露 requested/effective 数据模式；同区域/模式/行业复用采集缓存。",
            "pharmacies",
            60.0,
        ),
        (
            "data.fetch_roads",
            _fetch_roads,
            "获取道路数据",
            "调用 MapDataService.acquire 获取区域道路数据（roads 数据层），披露 requested/effective 数据模式；同区域/模式/行业复用采集缓存。",
            "roads",
            60.0,
        ),
        (
            "data.fetch_waterways",
            _fetch_waterways,
            "获取水系数据",
            "调用 MapDataService.acquire 获取区域水系数据（waterways 数据层），披露 requested/effective 数据模式；同区域/模式/行业复用采集缓存。",
            "waterways",
            60.0,
        ),
    ):
        registry.register(
            SkillDefinition(
                name=name,
                version="1.0.0",
                title=title,
                description=desc + f"（layer={layer}）",
                input_model=FetchLayerInput,
                output_model=FetchLayerOutput,
                handler=handler,
                data_dependencies=("AMap/OSM/Mock provider via MapDataService", "region_store"),
                timeout_seconds=timeout,
                risk_level="MEDIUM",
                permissions=("read:map_data", "read:region_store"),
            )
        )
    registry.register(
        SkillDefinition(
            name="spatial.normalize",
            version="1.0.0",
            title="标准化空间数据",
            description="将 UnifiedDataset 字典按区域几何裁剪/坐标统一/有效性处理（仅调用 SpatialNormalizer，不计算覆盖或候选）。",
            input_model=NormalizeDatasetsInput,
            output_model=NormalizeDatasetsOutput,
            handler=_normalize,
            data_dependencies=("region_store", "UnifiedDataset"),
            timeout_seconds=60.0,
            risk_level="LOW",
            permissions=("read:region_store",),
        )
    )
    registry.register(
        SkillDefinition(
            name="coverage.euclidean",
            version="1.0.0",
            title="欧氏距离现状覆盖分析",
            description="按既有药店点与 thresholdMeters 调用既有 analyze_euclidean_coverage，返回欧氏面积覆盖指标（不计算需求代理/MCLP/候选点）。",
            input_model=CoverageEuclideanInput,
            output_model=CoverageEuclideanOutput,
            handler=_coverage_euclidean,
            data_dependencies=("region_store", "UnifiedDataset pharmacies"),
            timeout_seconds=120.0,
            risk_level="LOW",
            permissions=("read:region_store",),
        )
    )
    registry.register(
        SkillDefinition(
            name="environment.detect",
            version="1.0.0",
            title="环境感知",
            description="基于区域与道路/水系/桥梁数据集计算环境摘要（道路密度、水系、桥梁/隧道标签），调用既有 analyze_environment。",
            input_model=DetectEnvironmentInput,
            output_model=DetectEnvironmentOutput,
            handler=_detect_environment,
            data_dependencies=("region_store", "UnifiedDataset"),
            timeout_seconds=30.0,
            risk_level="LOW",
            permissions=("read:region_store",),
        )
    )
    registry.register(
        SkillDefinition(
            name="candidate.generate_and_score",
            version="1.0.0",
            title="生成并单点评分候选",
            description="基于区域/药店/阈值/期望新增数量，经需求代理网格 + 既有 generate_candidates 生成候选点并做单点评分；k=0 时不生成。不做 MCLP/What-if，候选点不等于可建设地块。",
            input_model=CandidateGenerateInput,
            output_model=CandidateGenerateOutput,
            handler=_generate_candidates,
            data_dependencies=("region_store", "UnifiedDataset pharmacies", "optional roads/waterways/demand anchors"),
            timeout_seconds=120.0,
            risk_level="MEDIUM",
            permissions=("read:region_store", "read:datasets"),
        )
    )
    registry.register(
        SkillDefinition(
            name="optimization.solve_mclp",
            version="1.0.0",
            title="MCLP 最大覆盖选址求解",
            description="通用最大覆盖选址工具：输入需求权重 weights 与覆盖矩阵 covering（covering[i] 为覆盖需求 i 的候选索引）及 k，调用既有 OR-Tools solve_mclp；不计算 GIS 覆盖矩阵。",
            input_model=SolveMclpInput,
            output_model=SolveMclpOutput,
            handler=_solve_mclp,
            data_dependencies=("weights/covering（上游单点评分/空间分析提供）",),
            timeout_seconds=60.0,
            risk_level="LOW",
            permissions=("read:weights", "read:covering"),
        )
    )
    registry.register(
        SkillDefinition(
            name="explanation.compose",
            version="1.0.0",
            title="组织解释文本",
            description="对结构化证据调用既有 ExplanationGenerator.polish 组织中文解读；只做语言润色，数字回查在生成器内，不计算任何指标。",
            input_model=ComposeExplanationInput,
            output_model=ComposeExplanationOutput,
            handler=_compose_explanation,
            data_dependencies=("structured evidence（来自任务结果或上游工具）",),
            timeout_seconds=45.0,
            risk_level="LOW",
            permissions=("read:evidence",),
        )
    )


__all__ = [
    "LocateRegionInput",
    "LocateRegionOutput",
    "FetchLayerInput",
    "FetchLayerOutput",
    "NormalizeDatasetsInput",
    "NormalizeDatasetsOutput",
    "CoverageEuclideanInput",
    "CoverageEuclideanOutput",
    "CandidateGenerateInput",
    "CandidateGenerateOutput",
    "SolveMclpInput",
    "SolveMclpOutput",
    "DetectEnvironmentInput",
    "DetectEnvironmentOutput",
    "ComposeExplanationInput",
    "ComposeExplanationOutput",
    "register_analysis_skills",
]
