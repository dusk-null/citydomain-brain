"""单任务运行时工作区：仅存在于执行线程/进程内存，不进入可序列化 State。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.application.map_data_service import AcquisitionOutcome
from app.domain.dataset import UnifiedDataset
from app.domain.region import RegionRecord
from app.spatial.candidates.generator import CandidateGenerationResult
from app.spatial.coverage.euclidean import CoverageResult
from app.spatial.demand.proxy import DemandGrid
from app.spatial.optimization.mclp import McplpSolution


@dataclass
class TaskWorkspace:
    task_id: str
    region: RegionRecord | None = None
    acquisition: AcquisitionOutcome | None = None
    datasets: dict[str, UnifiedDataset] = field(default_factory=dict)
    coverage: CoverageResult | None = None
    demand_grid: DemandGrid | None = None
    candidate_result: CandidateGenerationResult | None = None
    optimization: McplpSolution | None = None
    network_access: dict[str, Any] | None = None
    walking_network: Any | None = None
    walking_access: dict[str, Any] | None = None
    walking_matrix: dict[str, Any] | None = None
    scenarios: list[dict[str, Any]] = field(default_factory=list)
    selection_method: str = ""
    candidate_payload: dict[str, Any] | None = None
    environment: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
    report_bundle: dict[str, Any] | None = None
    layers: list[dict[str, Any]] = field(default_factory=list)
    result_payload: dict[str, Any] | None = None
    task_plan: dict[str, Any] | None = None
