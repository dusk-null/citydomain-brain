"""依赖容器：唯一组装入口。

Infrastructure 负责选择 Store/Publisher/Providers 并组装 Application 用例；Agent 的具体图/ToolLoop/
Gate 也在这一外层组合，但仍通过 Application 端口与用例服务调用业务能力。
"""

from __future__ import annotations

from typing import Any

from app.agent.conversation.builder import CONVERSATION_NODE_NAMES, build_conversation_workflow
from app.agent.conversational_llm import ConversationalGate
from app.agent.graph.builder import build_workflow
from app.agent.llm import ExplanationGenerator, RequestParser
from app.agent.map_location_intent import MapLocationIntentClassifier
from app.agent.registry.capabilities import build_default_registry
from app.agent.short_term_memory import ConversationSummarizer
from app.agent.skills.region_skills import build_default_skill_registry
from app.agent.tool_loop import AgentToolLoop
from app.application.agent_chat_service import AgentChatService
from app.application.agent_parameter_governance import ParameterGovernanceService
from app.application.agent_parse_service import AgentParseService
from app.application.agent_query_service import AgentQueryService
from app.application.agent_request_parsing import RequestParsingService
from app.application.agent_session_service import AgentSessionService
from app.application.analysis_toolbox import AnalysisToolbox
from app.application.map_data_service import MapDataService
from app.application.map_location_service import MapLocationService
from app.application.region_service import RegionService
from app.application.services import ApplicationServices
from app.application.spatial_normalizer import SpatialNormalizer
from app.application.task_service import TaskService
from app.application.workspace import TaskWorkspace
from app.application.workspace_registry import WorkspaceRegistry
from app.applications.registry import ApplicationRegistry
from app.core.config import MEMORY_DATABASE_URL, Settings
from app.infrastructure.events import EventPublisher
from app.infrastructure.executor import TaskExecutor
from app.infrastructure.sqlite_store import SqliteStore
from app.infrastructure.store import InMemoryStore
from app.providers.amap.client import AmapProvider
from app.providers.elevation.client import ElevationProvider
from app.providers.mock.provider import MockDataProvider
from app.providers.osm.client import OsmProvider


class Container:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        database_url = (getattr(settings, "database_url", "") or "").strip()
        if database_url.startswith("sqlite:///") and len(database_url) > len("sqlite:///"):
            self.persistent_store = True
            self.store = SqliteStore(database_url)
        elif database_url == MEMORY_DATABASE_URL:
            # 只有显式 memory://（由配置的 DATABASE_URL=memory 规范化而来）才使用进程内存。
            self.persistent_store = False
            self.store = InMemoryStore()
        else:
            raise ValueError(
                "DATABASE_URL 配置无效：仅支持 sqlite:///<文件路径>（默认 SQLite）或显式内存模式 DATABASE_URL=memory；"
                "不会静默回退到 InMemoryStore"
            )
        self.publisher = EventPublisher(self.store)
        self.workspace_registry = WorkspaceRegistry()
        self.workspaces = self.workspace_registry.workspaces

        # ---- Providers：仅 Container 选择具体实现 ---------------------------------
        self.amap = AmapProvider(settings)
        self.osm = OsmProvider(settings)
        self.mock = MockDataProvider()
        self.elevation = ElevationProvider(settings)

        # ---- Application 用例服务 -------------------------------------------------
        self.applications = ApplicationRegistry()
        self.capabilities = build_default_registry()
        self.region_service = RegionService(self.store, self.amap)
        self.map_data = MapDataService(settings, self.amap, self.osm, self.mock, self.elevation)
        self.normalizer = SpatialNormalizer()
        self.task_service = TaskService(settings, self.store, self.applications, self.publisher)

        # ---- Agent 组件（由容器组装；不持有具体 Store/Provider 引用） ----------------
        self.parser = RequestParser(settings, applications=self.applications)
        self.explainer = ExplanationGenerator(settings)
        # 所有 Agent 工作流共享的解析与参数治理（不重复实现）
        self.request_parsing = RequestParsingService(self.parser)
        self.parameter_governance = ParameterGovernanceService()
        self.toolbox = AnalysisToolbox(
            settings=settings,
            region_service=self.region_service,
            map_data=self.map_data,
            applications=self.applications,
            normalizer=self.normalizer,
            explainer=self.explainer,
        )
        self.application_services = ApplicationServices(
            settings=settings,
            applications=self.applications,
            region_service=self.region_service,
            map_data=self.map_data,
            normalizer=self.normalizer,
            toolbox=self.toolbox,
            task_service=self.task_service,
            explainer=self.explainer,
        )
        self.skills = build_default_skill_registry()
        self.short_term_summarizer = ConversationSummarizer(settings)
        self.agent_session = AgentSessionService(
            self.store, settings=settings, summarizer=self.short_term_summarizer
        )
        self.agent_query = AgentQueryService(task_store=self.store, session_store=self.store)
        self.map_location = MapLocationService(places=self.amap, region_store=self.store)
        self.agent_tool_loop = AgentToolLoop(
            settings,
            query_service=self.agent_query,
            task_service=self.task_service,
            skills=self.skills,
            application=self.application_services,
        )
        self.chat_gate = ConversationalGate(settings)
        self.conversation_graph, self.conversation_nodes = build_conversation_workflow(
            application=self.application_services,
            skills=self.skills,
            request_parsing_service=self.request_parsing,
            parameter_governance=self.parameter_governance,
        )
        self.agent_chat = AgentChatService(
            settings=settings,
            session_service=self.agent_session,
            conversation_workflow=self.conversation_graph,
            conversation_node_names=CONVERSATION_NODE_NAMES,
            conversational_gate=self.chat_gate,
            tool_loop=self.agent_tool_loop,
            map_location=self.map_location,
            map_location_intent=MapLocationIntentClassifier(settings),
        )
        self.agent_parse = AgentParseService(
            region_store=self.store,
            region_service=self.region_service,
            request_parsing_service=self.request_parsing,
            parameter_governance=self.parameter_governance,
            session_service=self.agent_session,
            applications=self.applications,
        )

        # ---- Analysis Workflow / Task Executor ------------------------------------
        self.analysis_workflow = build_workflow(
            task_store=self.store,
            publisher=self.publisher,
            application=self.application_services,
            request_parsing_service=self.request_parsing,
            parameter_governance=self.parameter_governance,
            explainer=self.explainer,
            capabilities=self.capabilities,
            skills=self.skills,
            workspace_getter=self.workspace_registry.get,
            checkpoint_hook_getter=lambda: getattr(self, "_checkpoint_hook", None),
        )
        self.graph = self.analysis_workflow.graph
        self.nodes = self.analysis_workflow.nodes
        self.executor = TaskExecutor(
            settings,
            store=self.store,
            publisher=self.publisher,
            workspaces=self.workspace_registry,
            workflow=self.analysis_workflow,
        )
        self.task_service.executor = self.executor
        # 启动恢复——QUEUED 重新排队；上次进程中断的 RUNNING 重置为 QUEUED 并重跑。
        self.recovery = self.executor.recover_tasks()

    def create_workspace(self, task_id: str) -> TaskWorkspace:
        return self.workspace_registry.create(task_id)

    def get_workspace(self, task_id: str) -> TaskWorkspace:
        return self.workspace_registry.get(task_id)

    def restore_workspace(self, task_id: str, workspace: TaskWorkspace) -> None:
        self.workspace_registry.restore(task_id, workspace)

    def remove_workspace(self, task_id: str) -> None:
        self.workspace_registry.remove(task_id)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False)


def build_container(settings: Settings) -> Container:
    return Container(settings)


def get_container(app: Any) -> Container:
    return app.state.container
