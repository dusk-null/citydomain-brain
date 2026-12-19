"""Application 用例服务集合（供 Agent/Skills 通过构造注入调用；不包含具体基础设施）。"""

from __future__ import annotations

from dataclasses import dataclass

from app.application.analysis_toolbox import AnalysisToolbox
from app.application.map_data_service import MapDataService
from app.application.ports import ExplanationPort
from app.application.region_service import RegionService
from app.application.spatial_normalizer import SpatialNormalizer
from app.application.task_service import TaskService
from app.applications.registry import ApplicationRegistry
from app.core.config import Settings


@dataclass(frozen=True)
class ApplicationServices:
    """Agent / Skill 可调用的 Application 能力边界；不暴露 Store、Provider、线程池或调用容器。"""

    settings: Settings
    applications: ApplicationRegistry
    region_service: RegionService
    map_data: MapDataService
    normalizer: SpatialNormalizer
    toolbox: AnalysisToolbox
    task_service: TaskService
    explainer: ExplanationPort


__all__ = ["ApplicationServices"]
