"""可被 Agent 白名单调用的 Skill/Tool 骨架。"""

from app.agent.skills.base import (
    SkillDefinition,
    SkillHandlerError,
    SkillInput,
    SkillResult,
)
from app.agent.skills.region_skills import build_default_skill_registry
from app.agent.skills.registry import SkillRegistry

__all__ = [
    "SkillDefinition",
    "SkillHandlerError",
    "SkillInput",
    "SkillResult",
    "SkillRegistry",
    "build_default_skill_registry",
]
