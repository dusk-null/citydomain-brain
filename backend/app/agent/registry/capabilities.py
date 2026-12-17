"""Capability Registry：Agent 只能选择已注册且前置条件满足的能力。

每项能力登记：名称、版本、输入/输出摘要、前置条件、数据依赖、超时、重试、风险、权限、启用状态。
执行节点在运行前再次检查前置条件，不能只信任规划结果。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Capability:
    name: str
    version: str
    title: str
    description: str
    input_summary: list[str]
    output_summary: list[str]
    requires: list[str]
    data_dependencies: list[str]
    timeout_seconds: float
    retry_policy: str
    risk_level: str
    permissions: list[str]
    enabled: bool = True
    disabled_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "inputSummary": self.input_summary,
            "outputSummary": self.output_summary,
            "preconditions": self.requires,
            "dataDependencies": self.data_dependencies,
            "timeoutSeconds": self.timeout_seconds,
            "retryPolicy": self.retry_policy,
            "riskLevel": self.risk_level,
            "permissions": self.permissions,
            "enabled": self.enabled,
            "disabledReason": self.disabled_reason,
        }


@dataclass
class CapabilityRegistry:
    registry_version: str = "1.0.0"
    capabilities: dict[str, Capability] = field(default_factory=dict)

    def register(self, capability: Capability) -> None:
        self.capabilities[capability.name] = capability

    def get(self, name: str) -> Capability:
        return self.capabilities[name]

    def check(self, name: str, context: dict[str, Any]) -> dict[str, Any]:
        cap = self.get(name)
        missing = [req for req in cap.requires if not context.get(req)]
        return {
            "name": name,
            "version": cap.version,
            "enabled": cap.enabled,
            "satisfied": cap.enabled and not missing,
            "missing": missing,
            "disabledReason": cap.disabled_reason,
        }

    def plan(self, context: dict[str, Any]) -> dict[str, Any]:
        items = [self.check(name, context) for name in self.capabilities]
        return {
            "registryVersion": self.registry_version,
            "capabilities": [cap.to_dict() | {"preconditionCheck": self.check(cap.name, context)} for cap in self.capabilities.values()],
            "selected": [item["name"] for item in items if item["satisfied"]],
            "skipped": [item["name"] for item in items if not item["satisfied"]],
        }


def build_default_registry() -> CapabilityRegistry:
    registry = CapabilityRegistry()
    registry.register(
        Capability(
            name="environment_detection",
            version="1.0.0",
            title="环境感知与路网诊断",
            description="汇总道路长度/密度、水系、桥梁隧道标签与步路网连通性诊断，仅用于解释与披露，不改变覆盖口径",
            input_summary=["region", "normalizedDatasets"],
            output_summary=["environmentSummary"],
            requires=["region", "datasets"],
            data_dependencies=["OSM road/waterway/bridge (REAL) or MOCK environment"],
            timeout_seconds=120,
            retry_policy="不重试（数据获取层已做有限重试）",
            risk_level="LOW",
            permissions=["read:datasets"],
        )
    )
    registry.register(
        Capability(
            name="euclidean_coverage",
            version="1.0.0",
            title="欧氏距离覆盖分析",
            description="在区域 UTM 米制投影下对既有药店做服务半径缓冲区并集、裁剪区域、计算面积覆盖与未覆盖区",
            input_summary=["region", "pharmacies", "serviceThresholdMeters"],
            output_summary=["coverageMetrics", "coverageGeometry", "uncoveredGeometry"],
            requires=["region", "datasets", "pharmacies", "threshold"],
            data_dependencies=["pharmacy POIs", "region geometry"],
            timeout_seconds=60,
            retry_policy="不重试",
            risk_level="MEDIUM",
            permissions=["compute:spatial"],
        )
    )
    registry.register(
        Capability(
            name="network_coverage",
            version="1.0.0",
            title="网络距离覆盖（条件能力）",
            description="基于路网最短路径的网络可达性覆盖；阶段 0 仅完成诊断，MVP 未开放为覆盖口径",
            input_summary=["region", "streetNetwork", "facilities", "threshold"],
            output_summary=["networkCoverageMetrics"],
            requires=["network_validated"],
            data_dependencies=["OSM walking network", "bridge/tunnel completeness"],
            timeout_seconds=180,
            retry_policy="不重试",
            risk_level="HIGH",
            permissions=["compute:spatial"],
            enabled=False,
            disabled_reason="MVP 仅开放欧氏距离覆盖；网络覆盖需完成阶段 4 质量门禁后方可启用，当前图层与指标均明确标注欧氏口径",
        )
    )
    registry.register(
        Capability(
            name="candidate_scoring",
            version="1.0.0",
            title="需求代理网格与候选点单点评分",
            description="生成需求代理网格，在未覆盖区生成候选点并执行硬约束过滤，按行业权重做可解释单点评分（不代表组合最优）",
            input_summary=["uncoveredArea", "demandAnchors", "roads", "waterways", "scoringConfig"],
            output_summary=["demandProxyGrid", "scoredCandidates"],
            requires=["region", "datasets", "uncovered_area", "demand_grid"],
            data_dependencies=[
                "region geometry",
                "demand anchor POIs (optional)",
                "roads (optional)",
                "waterways (optional)",
            ],
            timeout_seconds=120,
            retry_policy="不重试",
            risk_level="MEDIUM",
            permissions=["compute:spatial"],
        )
    )
    registry.register(
        Capability(
            name="mclp",
            version="1.0.0",
            title="MCLP 最大覆盖组合优化（CP-SAT）",
            description="在新增设施数量预算下，从未被既有设施覆盖的需求代理权重出发，选择组合覆盖增益最大的候选点集合",
            input_summary=["demandWeights", "coverageMatrix", "newFacilityCount"],
            output_summary=["optimizationStatus", "selectedCandidateIds", "objectiveValue", "whatIfScenarios"],
            requires=["candidates", "demand_grid", "facility_budget"],
            data_dependencies=["scoredCandidates", "demandProxyGrid", "existingFacilities"],
            timeout_seconds=30,
            retry_policy="不重试（时间限制内返回 OPTIMAL/FEASIBLE/TIMEOUT）",
            risk_level="MEDIUM",
            permissions=["compute:optimization"],
        )
    )
    registry.register(
        Capability(
            name="evidence_explanation",
            version="1.0.0",
            title="证据约束的解释与报告生成",
            description="将结构化指标、数据来源、算法口径与限制组织为中文报告；LLM 仅可润色语言且数字必须通过证据校验",
            input_summary=["evidenceBundle"],
            output_summary=["summary", "report", "explanation"],
            requires=["metrics", "candidates"],
            data_dependencies=["analysis result payload"],
            timeout_seconds=60,
            retry_policy="LLM 润色失败回退确定性模板",
            risk_level="LOW",
            permissions=["format:report"],
        )
    )
    return registry
