"""依赖容器：组装 providers、application services、Agent graph、executor 与存储。"""

from __future__ import annotations

import threading
from typing import Any

from app.agent.graph.builder import build_workflow
from app.agent.llm import ExplanationGenerator, RequestParser
from app.agent.registry.capabilities import build_default_registry
from app.agent.skills.region_skills import build_default_skill_registry
from app.application.agent_chat_service import AgentChatService
from app.application.agent_parse_service import AgentParseService
from app.application.analysis_toolbox import AnalysisToolbox
from app.application.map_data_service import MapDataService
from app.application.region_service import RegionService
from app.application.spatial_normalizer import SpatialNormalizer
from app.application.task_service import TaskService
from app.application.workspace import TaskWorkspace
from app.applications.registry import ApplicationRegistry
from app.core.config import MEMORY_DATABASE_URL, Settings
from app.infrastructure.events import EventPublisher
from app.infrastructure.executor import TaskExecutor
from app.infrastructure.sqlite_store import SqliteStore
from app.infrastructure.store import InMemoryStore
from app.providers.amap.client import AmapProvider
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

        self.amap = AmapProvider(settings)
        self.osm = OsmProvider(settings)
        self.mock = MockDataProvider()
        self.applications = ApplicationRegistry()
        self.capabilities = build_default_registry()

        self.region_service = RegionService(self.store, self.amap)
        self.map_data = MapDataService(settings, self.amap, self.osm, self.mock)
        self.normalizer = SpatialNormalizer()
        self.parser = RequestParser(settings)
        self.explainer = ExplanationGenerator(settings)
        # 阶段 8：GIS/数据/解释白名单 Skill 的 Application 入口（独立于任务执行图）
        self.toolbox = AnalysisToolbox(
            settings=settings,
            region_service=self.region_service,
            map_data=self.map_data,
            applications=self.applications,
            normalizer=self.normalizer,
            explainer=self.explainer,
        )
        self.skills = build_default_skill_registry()
        self.agent_parse = AgentParseService(self)
        self.agent_chat = AgentChatService(self)

        self.workspaces: dict[str, TaskWorkspace] = {}
        self._workspaces_lock = threading.RLock()

        self.task_service = TaskService(settings, self.store, self.applications, self.publisher)

        # 图节点通过 container 访问服务；State 仅保存可序列化数据
        self.graph, self.nodes = build_workflow(self)
        self.executor = TaskExecutor(self)
        self.task_service.executor = self.executor
        # 阶段 19：启动恢复——QUEUED 重新排队；上次进程中断的 RUNNING 重置为 QUEUED 并重跑。
        # 在响应请求前完成提交；实际执行在后台线程池，跨实例通过 SQLite 原子 claim 保证只执行一次。
        self.recovery = self.executor.recover_tasks() if hasattr(self.executor, "recover_tasks") else {}

    def create_workspace(self, task_id: str) -> TaskWorkspace:
        with self._workspaces_lock:
            ws = TaskWorkspace(task_id=task_id)
            self.workspaces[task_id] = ws
            return ws

    def get_workspace(self, task_id: str) -> TaskWorkspace:
        with self._workspaces_lock:
            return self.workspaces[task_id]

    def restore_workspace(self, task_id: str, workspace: TaskWorkspace) -> None:
        with self._workspaces_lock:
            self.workspaces[task_id] = workspace

    def remove_workspace(self, task_id: str) -> None:
        with self._workspaces_lock:
            self.workspaces.pop(task_id, None)

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False)


def build_container(settings: Settings) -> Container:
    return Container(settings)


def get_container(app: Any) -> Container:
    return app.state.container
