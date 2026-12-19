"""第三阶段架构门禁：分层依赖方向、Provider 统一协议、Container 组装与 Agent 边界。"""

from __future__ import annotations

import ast
from pathlib import Path

from app.application.agent_budget import AgentBudgetExceeded
from app.application.map_data_service import MapDataService
from app.application.ports import (
    AgentConversationWorkflowPort,
    AgentSessionStorePort,
    AgentToolLoopPort,
    AmapPoiPort,
    AnalysisWorkflowPort,
    ConversationalGatePort,
    EventPublisherPort,
    ExplanationPort,
    GeocoderPort,
    MockMapDataPort,
    OsmEnvironmentPort,
    RegionStorePort,
    RequestParserPort,
    TaskStorePort,
)
from app.application.services import ApplicationServices
from app.infrastructure.container import Container
from tests.conftest import make_settings

APP_ROOT = Path(__file__).resolve().parents[2] / "app"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def _violations(directory: Path, forbidden_prefixes: tuple[str, ...]) -> list[tuple[str, str]]:
    bad: list[tuple[str, str]] = []
    for path in sorted(directory.rglob("*.py")):
        for imported in _imports(path):
            if any(imported == prefix or imported.startswith(prefix + ".") for prefix in forbidden_prefixes):
                bad.append((str(path.relative_to(APP_ROOT.parent.parent)), imported))
    return bad


def test_application_does_not_import_concrete_providers_stores_or_agent():
    forbidden = (
        "app.providers",
        "app.infrastructure",
        "app.agent",
        "sqlite3",
        "fastapi",
        "langchain",
        "langgraph",
        "app.schemas",
    )
    assert _violations(APP_ROOT / "application", forbidden) == []
    for path in (APP_ROOT / "application").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        assert not names & {"InMemoryStore", "SqliteStore", "AmapProvider", "OsmProvider", "MockDataProvider"}, path


def test_domain_has_no_framework_infrastructure_or_agent_dependencies():
    forbidden = (
        "app.infrastructure",
        "app.providers",
        "app.agent",
        "app.application",
        "app.api",
        "fastapi",
        "langchain",
        "langgraph",
        "sqlite3",
        "sqlalchemy",
        "httpx",
        "requests",
    )
    assert _violations(APP_ROOT / "domain", forbidden) == []
    assert _violations(APP_ROOT / "spatial", forbidden) == []


def test_api_layer_does_not_import_providers_concrete_storage_or_agent():
    forbidden = ("app.providers", "app.infrastructure", "app.agent", "sqlite3")
    assert _violations(APP_ROOT / "api", forbidden) == []
    for path in (APP_ROOT / "api").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "container.store" not in source, path


def test_agent_depends_on_application_ports_not_concrete_infrastructure_or_providers():
    forbidden = ("app.providers", "app.infrastructure", "sqlite3", "fastapi")
    assert _violations(APP_ROOT / "agent", forbidden) == []
    # Agent 不再从 Container 上直接取 Store / Provider；旧 container 参数/属性已移除。
    for path in (APP_ROOT / "agent").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "self.container" not in source, path
        assert "container.store" not in source, path
        assert "container.amap" not in source, path
        assert "container.publisher" not in source, path


def test_container_composes_application_provider_and_agent_ports():
    container = Container(make_settings(database_url="memory", data_mode="MOCK"))
    try:
        # Providers implement business ports; Application holds only these protocol-typed references.
        assert isinstance(container.amap, GeocoderPort)
        assert isinstance(container.amap, AmapPoiPort)
        assert isinstance(container.osm, OsmEnvironmentPort)
        assert isinstance(container.mock, MockMapDataPort)
        assert isinstance(container.region_service.amap, GeocoderPort)
        assert isinstance(container.map_data.amap, AmapPoiPort)
        assert isinstance(container.map_data.osm, OsmEnvironmentPort)
        assert isinstance(container.map_data.mock, MockMapDataPort)

        # Stores/publisher implement the Application ports (same object still used by both stores).
        assert isinstance(container.store, TaskStorePort)
        assert isinstance(container.store, RegionStorePort)
        assert isinstance(container.store, AgentSessionStorePort)
        assert isinstance(container.publisher, EventPublisherPort)
        assert isinstance(container.task_service.store, TaskStorePort)
        assert isinstance(container.task_service.publisher, EventPublisherPort)

        # Agent implementations satisfy the Application-owned ports; Container is the only assembler.
        assert container.agent_chat.settings is container.settings
        assert container.agent_chat.graph is container.conversation_graph
        assert isinstance(container.agent_chat.chat_gate, ConversationalGatePort)
        assert isinstance(container.agent_chat.graph, AgentConversationWorkflowPort)
        assert isinstance(container.agent_chat.agent_loop, AgentToolLoopPort)
        assert isinstance(container.analysis_workflow, AnalysisWorkflowPort)
        assert isinstance(container.agent_parse.parser, RequestParserPort)
        assert isinstance(container.toolbox.explainer, ExplanationPort)
        assert isinstance(container.application_services, ApplicationServices)
        assert container.application_services.task_service is container.task_service
        assert container.application_services.map_data is container.map_data
        assert container.agent_query.task_store is container.store
        assert container.agent_query.session_store is container.store
        assert container.executor.workflow is container.analysis_workflow
        # 只存在一套共享 Provider/Store 实例，没有为各服务重复初始化。
        assert container.region_service.amap is container.map_data.amap is container.amap
        assert container.task_service.store is container.executor.store is container.store
        # 预算异常由 Application 定义；Agent 使用同一预算体系。
        assert issubclass(AgentBudgetExceeded, RuntimeError)
    finally:
        container.shutdown()


def test_application_services_accept_structural_provider_ports_without_real_providers():
    from app.application.ports import AmapPoiPort, MockMapDataPort, OsmEnvironmentPort, RegionStorePort
    from app.application.region_service import RegionService

    calls: list[tuple] = []

    class FakeAmap:
        def fetch_pois(self, keywords, bbox_gcj02, *, dataset_type="POI", max_pages=10):
            calls.append((keywords, bbox_gcj02, dataset_type, max_pages))
            return {"dataset_type": dataset_type}

        def geocode(self, address, city=None):
            return type("Geo", (), {"api_dump": lambda self: {"address": address, "provider": "FAKE"}})()

        def fetch_district(self, name, city=None, level="DISTRICT"):
            return type("District", (), {"api_dump": lambda self: {"name": name, "provider": "FAKE"}})()

    class FakeOsm:
        def available(self):
            return True

        def fetch_bundle(self, bbox):
            return {}

        def fetch_walking_network_stats(self, bbox):
            return {"available": False}

    class FakeMock:
        def fetch_pharmacies(self, geom):
            return {"mock": "pharmacies"}

        def fetch_demand_anchors(self, geom):
            return {"mock": "anchors"}

        def fetch_environment(self, geom):
            return {}

    class FakeRegionStore:
        def add_region(self, region):
            return None

        def get_region(self, region_id):
            return None

    amap = FakeAmap()
    osm = FakeOsm()
    mock = FakeMock()
    assert isinstance(amap, AmapPoiPort) and isinstance(amap, GeocoderPort)
    assert isinstance(osm, OsmEnvironmentPort)
    assert isinstance(mock, MockMapDataPort)
    assert isinstance(FakeRegionStore(), RegionStorePort)

    map_data = MapDataService(make_settings(database_url="memory"), amap, osm, mock)
    assert map_data.fetch_water_risk_pois("公园", (1.0, 2.0, 3.0, 4.0), max_pages=1) == {"dataset_type": "WATER_RISK_POI"}
    assert calls[-1] == ("公园", (1.0, 2.0, 3.0, 4.0), "WATER_RISK_POI", 1)
    region_service = RegionService(FakeRegionStore(), amap)
    assert region_service.geocode("测试地址")["provider"] == "FAKE"
