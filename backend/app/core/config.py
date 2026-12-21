"""应用配置。

所有配置项名称与《11-部署与环境配置文档》保持一致；服务端密钥只从后端环境变量读取。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DATABASE_URL = f"sqlite:///{(BACKEND_DIR / 'data' / 'citydomain.sqlite3').as_posix()}"
MEMORY_DATABASE_URL = "memory://"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_fallback_model: str = ""
    deepseek_timeout_seconds: float = 45.0
    # 可选的生成 seed（写入审计元数据；默认 None 表示不向 Provider 传递，由 Provider 默认策略决定）
    deepseek_seed: int | None = None
    # LLM 结构化输出非法/超时的有限重试次数（默认 2 次尝试，失败后回退确定性规则并披露）
    deepseek_parse_max_attempts: int = 2
    # 对话回合预算/循环上限（阶段 6）：超限显式失败（error_card/agent_error），不伪装成功
    agent_turn_timeout_seconds: float = 60.0
    # ToolLoop 一轮可能同时包含工具选择模型 + analysis_run_workflow 内的解析模型；
    # 预算按“本轮实际累计 token”统一计量，默认值需容纳这两次真实模型调用（旧值 8000 会被正常请求耗尽）。
    agent_max_tokens_per_turn: int = 16000
    agent_max_tool_calls: int = 4
    # 阶段 21：LLM 自主多工具循环（function calling）；测试默认关闭，仅走确定性兼容路径
    agent_loop_enabled: bool = True
    agent_loop_max_steps: int = 6
    agent_loop_semantic_verifier: bool = True
    # 阶段 30：LLM 韧性（每模型熔断/有限重试/可选同 provider fallback 模型）
    llm_max_attempts: int = 2
    llm_retry_backoff_seconds: float = 0.5
    llm_circuit_fail_threshold: int = 3
    llm_circuit_reset_seconds: float = 30.0
    agent_max_clarification_rounds: int = 6
    # 服务端待确认草稿的有效期；过期必须重新提交需求生成新的确认卡/凭据
    agent_confirmation_ttl_seconds: float = 600.0
    # 多轮地点消歧待处理交互的有效期与查询占位租约（复用 SQLite agent_sessions）
    agent_map_pending_ttl_seconds: float = 600.0
    agent_map_pending_claim_ttl_seconds: float = 30.0
    # 是否允许 Agent 使用 LLM 解析需求；无 Key 时自动使用确定性规则解析
    agent_llm_enabled: bool = True
    # 是否允许 LLM 对结构化证据做语言润色（结果中的数字与结论始终来自确定性计算）
    agent_explanation_enabled: bool = True

    amap_web_service_key: str = ""
    amap_js_key: str = ""
    amap_security_code: str = ""
    amap_timeout_seconds: float = 15.0
    amap_max_retries: int = 2
    # 高德免费 Key 常见并发/QPS 限制（10021 CUQPS_HAS_EXCEEDED_THE_LIMIT）：顺序请求间隔默认 0.4s（约 2.5 QPS）
    amap_request_interval_seconds: float = 0.4
    amap_poi_max_pages: int = 10
    amap_demand_poi_max_pages: int = 4

    data_mode: str = "REAL"
    osm_enabled: bool = True
    # OSM 实时主源为 Overpass；OSM API 0.6 map 仅作备用（不使用 MOCK/假数据）
    osm_online_fallback_enabled: bool = True
    osm_online_api_url: str = "https://api.openstreetmap.org/api/0.6/map"
    osm_online_timeout_seconds: float = 12.0
    osm_online_max_attempts: int = 2
    osm_online_failure_cooldown_seconds: float = 300.0
    # 实时拉取（Overpass API）：查询真实道路/水系（含 multipolygon relation 水体）
    osm_overpass_enabled: bool = True
    osm_overpass_api_url: str = "https://overpass.openstreetmap.fr/api/interpreter"
    osm_overpass_timeout_seconds: float = 25.0
    osm_overpass_max_attempts: int = 2
    # 实时 Provider 进程内缓存：TTL + 上限，避免长期陈旧/无界增长（不引入 Redis）
    osm_cache_ttl_seconds: float = 900.0
    osm_cache_max_entries: int = 32
    # OSM API map 单次 bbox 面积上限（平方度）；2km 半径缓冲区约 0.0016，远小于该值
    osm_online_max_bbox_area_degrees: float = 0.2
    network_diagnostics_enabled: bool = True

    # 默认 SQLite 持久化（重启恢复/多实例共享）；空值按默认 SQLite 处理；显式内存必须写 memory。
    database_url: str = DEFAULT_DATABASE_URL
    redis_url: str = ""

    task_max_workers: int = 2
    # 阶段 26：多实例任务租约/心跳（秒）；进程崩溃后最多等待租约过期，新实例才回收 RUNNING 任务
    task_lease_seconds: float = 60.0
    task_heartbeat_seconds: float = 15.0
    # 阶段 29：可选 API Key/RBAC 与按分钟滑动窗口限流（默认关闭 auth；限流 0=关闭）
    api_auth_enabled: bool = False
    api_read_token: str = ""
    api_write_token: str = ""
    api_admin_token: str = ""
    rate_limit_per_minute: int = 600
    sse_poll_interval_seconds: float = 0.15
    sse_heartbeat_seconds: float = 15.0
    mclp_time_limit_seconds: float = 5.0
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"

    @model_validator(mode="after")
    def _normalize_database_url(self) -> Settings:
        """空 DATABASE_URL 不改变默认 SQLite；只接受 sqlite:/// 路径或显式 memory；非法值解析即失败。"""
        raw = (self.database_url or "").strip()
        if not raw:
            self.database_url = DEFAULT_DATABASE_URL
        elif raw.lower() in {"memory", "memory://", "in-memory", "inmemory"}:
            self.database_url = MEMORY_DATABASE_URL
        elif raw.startswith("sqlite:///"):
            path_part = raw[len("sqlite:///") :].strip()
            if not path_part:
                raise ValueError("DATABASE_URL 配置无效：sqlite:/// 后必须提供数据库文件路径；如需内存模式请显式设置 DATABASE_URL=memory")
            self.database_url = raw
        else:
            raise ValueError(
                "DATABASE_URL 配置无效：仅支持 sqlite:///<文件路径>（默认 SQLite）或显式内存模式 DATABASE_URL=memory；"
                "不允许静默回退 InMemoryStore"
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
