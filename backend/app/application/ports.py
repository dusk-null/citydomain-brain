"""Application 使用的最小端口协议。

Infrastructure 的存储/事件实现和 Providers 的外部数据实现通过构造注入满足这些协议；
Application 不导入 FastAPI、SQLite、AMap/OSM SDK 或具体 Agent 节点实现。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from shapely.geometry.base import BaseGeometry

from app.domain.dataset import UnifiedDataset
from app.domain.enums import TaskStatus
from app.domain.events import EventEnvelope
from app.domain.map_location import MapLocationIntentDecision, PlaceCandidate
from app.domain.region import RegionRecord
from app.domain.task import TaskRecord


@runtime_checkable
class RegionStorePort(Protocol):
    def add_region(self, region: RegionRecord) -> None: ...

    def get_region(self, region_id: str) -> RegionRecord | None: ...


@runtime_checkable
class TaskStorePort(Protocol):
    """任务状态/配置/审计/结果/图层/租约/checkpoint 的持久化端口。"""

    lock: Any

    def create_task(
        self,
        task: TaskRecord,
        explicit_config: dict[str, Any],
        parsed_config: dict[str, Any] | None = None,
        auto_config: dict[str, Any] | None = None,
    ) -> None: ...

    def get_task(self, task_id: str) -> TaskRecord | None: ...

    def list_tasks(self) -> list[TaskRecord]: ...

    def update_task(self, task_id: str, mutator: Callable[[TaskRecord], None]) -> TaskRecord: ...

    def set_task_status(self, task_id: str, target: TaskStatus, **fields: Any) -> TaskRecord: ...

    def get_region(self, region_id: str) -> RegionRecord | None: ...

    def get_explicit_config(self, task_id: str) -> dict[str, Any]: ...

    def set_explicit_config(self, task_id: str, config: dict[str, Any]) -> None: ...

    def get_parsed_config(self, task_id: str) -> dict[str, Any]: ...

    def get_auto_config(self, task_id: str) -> dict[str, Any]: ...

    def reset_task_for_retry(self, task_id: str) -> TaskRecord | None: ...

    def requeue_interrupted_task(self, task_id: str) -> bool: ...

    def is_cancel_requested(self, task_id: str) -> bool: ...

    def request_cancel(self, task_id: str) -> tuple[TaskRecord | None, TaskStatus | None]: ...

    def claim_queued_task(self, task_id: str, started_at: str, *, owner_id: str = "local", lease_seconds: float = 60.0) -> TaskRecord | None: ...

    def heartbeat_task_lease(self, task_id: str, owner_id: str, lease_seconds: float = 60.0) -> bool: ...

    def get_task_lease(self, task_id: str) -> dict[str, Any] | None: ...

    def release_task_lease(self, task_id: str, owner_id: str) -> bool: ...

    def save_task_checkpoint(self, task_id: str, node: str, state: dict[str, Any], workspace_blob: bytes) -> None: ...

    def get_task_checkpoint(self, task_id: str) -> dict[str, Any] | None: ...

    def delete_task_checkpoint(self, task_id: str) -> None: ...

    def append_audit(self, task_id: str, entry: dict[str, Any]) -> dict[str, Any]: ...

    def get_audit_log(self, task_id: str) -> list[dict[str, Any]]: ...

    def append_event(self, event: EventEnvelope) -> None: ...

    def get_events(self, task_id: str) -> list[EventEnvelope]: ...

    def event_index(self, task_id: str, last_event_id: str | None) -> int: ...

    def set_result(self, task_id: str, result: dict[str, Any]) -> None: ...

    def get_result(self, task_id: str) -> dict[str, Any] | None: ...

    def set_candidates(self, task_id: str, payload: dict[str, Any]) -> None: ...

    def get_candidates(self, task_id: str) -> dict[str, Any] | None: ...

    def set_layers(self, task_id: str, layers: list[dict[str, Any]]) -> None: ...

    def get_layer_payloads(self, task_id: str) -> dict[str, dict[str, Any]]: ...

    def get_layer(self, task_id: str, layer_id: str) -> dict[str, Any] | None: ...


@runtime_checkable
class AgentSessionStorePort(Protocol):
    """Agent 会话草稿/对话历史/长期偏好的持久化端口（Application 的 Agent 服务使用）。"""

    def get_agent_session(self, session_id: str) -> dict[str, Any] | None: ...

    def mutate_agent_session(self, session_id: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]: ...

    def get_agent_memory(self, memory_key: str) -> dict[str, Any]: ...

    def mutate_agent_memory(self, memory_key: str, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]: ...


@runtime_checkable
class EventPublisherPort(Protocol):
    def publish(self, task_id: str, event_type: str, data: dict[str, Any] | None = None) -> EventEnvelope: ...


# ---------------------------------------------------------------------------
# Providers：按业务能力定义，不机械复制 SDK 的所有方法
# ---------------------------------------------------------------------------
class RegionLookupResultPort(Protocol):
    def api_dump(self) -> dict[str, Any]: ...


@runtime_checkable
class GeocoderPort(Protocol):
    """行政区/地址地理编码能力（AmapProvider 实现）。"""

    def geocode(self, address: str, city: str | None = None) -> RegionLookupResultPort: ...

    def fetch_district(self, name: str, city: str | None = None, level: str = "DISTRICT") -> RegionLookupResultPort: ...


@runtime_checkable
class PlaceSearchPort(Protocol):
    """地图地点关键词搜索（Provider 返回 GCJ-02 候选，Application 统一转 WGS84）。"""

    def search_places(
        self, keyword: str, *, city: str | None = None, limit: int = 5
    ) -> list[PlaceCandidate]: ...


@runtime_checkable
class MapLocationIntentClassifierPort(Protocol):
    """受限 LLM 意图分类器（仅在确定性规则未命中且消息具有地图定位线索时补充）。"""

    available: bool

    def classify(self, message: str) -> MapLocationIntentDecision | None: ...


@runtime_checkable
class AmapPoiPort(Protocol):
    """高德 POI 分页检索能力（药店/需求锚点/水体风险 POI 共用）。"""

    def fetch_pois(
        self,
        keywords: str,
        bbox_gcj02: tuple[float, float, float, float],
        *,
        dataset_type: str = "POI",
        max_pages: int = 10,
    ) -> UnifiedDataset: ...


@runtime_checkable
class OsmEnvironmentPort(Protocol):
    """实时 OSM 环境数据能力（道路/水系/桥隧与可选路网诊断）。"""

    def available(self) -> bool: ...

    def fetch_bundle(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, UnifiedDataset]: ...

    def fetch_walking_network_stats(self, bbox_wgs84: tuple[float, float, float, float]) -> dict[str, Any]: ...


@runtime_checkable
class ElevationSamplingPort(Protocol):
    """DEM 批量高程采样能力（公共高程接口；失败返回 None，由上层显式降级披露）。"""

    def sample_many(self, points_wgs84: list[tuple[float, float]]) -> list[float | None]: ...


@runtime_checkable
class MockMapDataPort(Protocol):
    """显式 MOCK 数据生成能力；只在 requestedMode=MOCK 时由 Application 调用。"""

    def fetch_pharmacies(self, region_geom: BaseGeometry) -> UnifiedDataset: ...

    def fetch_demand_anchors(self, region_geom: BaseGeometry) -> UnifiedDataset: ...

    def fetch_environment(self, region_geom: BaseGeometry) -> dict[str, UnifiedDataset]: ...


# ---------------------------------------------------------------------------
# Agent 能力端口：Application 定义，具体 LangGraph/ToolLoop 实现在 Agent 层注入
# ---------------------------------------------------------------------------
@runtime_checkable
@runtime_checkable
class ParseOutcomePort(Protocol):
    parsed: Any
    source: str
    warning: str | None
    model: str | None
    temperature: float | None
    seed: int | None
    prompt_version: str | None
    raw_output: str | None
    token_usage: dict[str, Any] | None
    attempts: int
    fallback_reason: str | None


@runtime_checkable
class RequestParserPort(Protocol):
    def parse(self, prompt: str, application_type: str = "PHARMACY") -> ParseOutcomePort: ...


@runtime_checkable
class ExplanationPort(Protocol):
    llm_available: bool

    def polish(self, evidence: dict[str, Any], summary: str) -> Any: ...


@runtime_checkable
class ConversationalGatePort(Protocol):
    llm_available: bool

    def decide(self, prompt: str, history: list[dict[str, str]] | None = None) -> tuple[Any, dict[str, Any]]: ...


@runtime_checkable
class ShortTermSummarizerPort(Protocol):
    """短期记忆滚动摘要器（Agent 层 LLM 实现；不可用时由应用层确定性摘要兜底）。"""

    available: bool

    def summarize(
        self,
        *,
        previous_summary: str,
        messages: list[dict[str, Any]],
        max_chars: int,
    ) -> dict[str, Any]: ...


@runtime_checkable
class AgentConversationWorkflowPort(Protocol):
    def invoke(self, state: dict[str, Any]) -> dict[str, Any]: ...

    def stream(self, state: dict[str, Any], stream_mode: str = "updates") -> Any: ...


class AgentLoopOutcomePort(Protocol):
    final_text: str
    pipeline_response: dict[str, Any] | None
    tool_trace: list[dict[str, Any]]
    llm_audit: dict[str, Any]
    steps: int
    tool_calls: int
    token_usage: dict[str, Any]
    reflections: int
    verification: dict[str, Any] | None


@runtime_checkable
class AgentToolLoopPort(Protocol):
    available: bool

    def run(self, **kwargs: Any) -> AgentLoopOutcomePort | None: ...


@runtime_checkable
class AnalysisWorkflowPort(Protocol):
    """任务执行器所需的已编译分析工作流能力（Agent 层实现，Infrastructure 只消费此端口）。"""

    graph: Any
    nodes: Any
    node_names: tuple[str, ...]

    def invoke(self, initial_state: dict[str, Any]) -> dict[str, Any]: ...

    def node_callable(self, name: str) -> Callable[[dict[str, Any]], dict[str, Any]]: ...

    def save_checkpoint(self, task_id: str, node_name: str, state_before: dict[str, Any], update: dict[str, Any] | None) -> None: ...


__all__ = [
    "RegionStorePort",
    "TaskStorePort",
    "AgentSessionStorePort",
    "EventPublisherPort",
    "RegionLookupResultPort",
    "GeocoderPort",
    "PlaceSearchPort",
    "MapLocationIntentClassifierPort",
    "AmapPoiPort",
    "OsmEnvironmentPort",
    "MockMapDataPort",
    "RequestParserPort",
    "ParseOutcomePort",
    "ExplanationPort",
    "ConversationalGatePort",
    "ShortTermSummarizerPort",
    "AgentConversationWorkflowPort",
    "AgentLoopOutcomePort",
    "AgentToolLoopPort",
    "AnalysisWorkflowPort",
]
