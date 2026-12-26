"""步行路网的常量与数据类型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import networkx as nx
from shapely.geometry import LineString

WALKING_NETWORK_METHOD = "OSM_WALKING_NETWORK_SHORTEST_PATH"

WALKING_NETWORK_VERSION = "3.1.0"

DEFAULT_WALK_SPEED_MPS = 1.25  # 基准 4.5 km/h，仅作位置相对比较的估算，不是实时步行导航

DEFAULT_MAX_SNAP_METERS = 500.0

DEFAULT_GAP_BRIDGE_MAX_METERS = 80.0

DEFAULT_DEM_MIN_EDGE_LENGTH_METERS = 20.0

DEFAULT_DEM_MAX_SAMPLE_POINTS = 400

_DEM_MAX_ABS_GRADE = 0.35  # DEM 端点高差推算坡度上限：超过视为建筑/树木/桥隧高程噪声，剔除不用

DEFAULT_TRAFFIC_MATCH_BUFFER_METERS = 30.0

_TRAFFIC_MIN_DIRECTION_ALIGNMENT = 0.5  # |cos(夹角)| ≥ 0.5（约 60° 内）才认为路况路段与步行边同向

TRAFFIC_STATUS_FACTORS = {
    "SMOOTH": 1.0,
    "SLOW": 1.15,
    "CONGESTED": 1.35,
    "SEVERE_CONGESTION": 1.6,
    "UNKNOWN": 1.0,
}

CROSSING_SNAP_TOLERANCE_METERS = 5.0

_MAX_GAP_BRIDGE_COMPONENTS = 400

_STEPS_TERRAIN_FACTOR = 2.2

_SURFACE_TERRAIN_FACTORS = {
    "cobblestone": 1.35,
    "sett": 1.2,
    "gravel": 1.25,
    "fine_gravel": 1.15,
    "unpaved": 1.15,
    "dirt": 1.15,
    "ground": 1.15,
    "grass": 1.25,
    "grass_paver": 1.1,
    "sand": 1.6,
    "mud": 1.6,
}

_SLOPE_IMPEDANCE_FACTOR = 4.0  # 阻抗系数 = 1 + 4 × |坡度|；10% 坡度 → 1.40

_CROSSING_WAIT_SECONDS = {
    "signal": 20.0,
    "zebra": 4.0,
    "marked": 5.0,
    "continental": 4.0,
    "uncontrolled": 6.0,
    "unmarked": 6.0,
    "informal": 6.0,
    "island": 4.0,
    "unknown": 8.0,
}

_WHEELCHAIR_BLOCKED = {"no", "private", "impassable"}

_NON_WALKABLE_HIGHWAYS = {
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "construction",
    "proposed",
    "raceway",
    "bus_guideway",
}

_SIDEWALK_VALUES = {"both", "left", "right", "yes", "separate"}

_FALSE_VALUES = {"", "no", "false", "0", "none"}

_NEGATIVE_ACCESS = {"no", "private"}

_POSITIVE_FOOT = {"yes", "designated", "permissive"}


@dataclass
class SnapResult:
    valid: bool
    reason: str | None = None
    snapDistanceMeters: float | None = None
    edge: tuple[Any, Any] | None = None
    alongFromStart: float | None = None
    lineLength: float | None = None
    snapPoint: tuple[float, float] | None = None
    original: tuple[float, float] | None = None


@dataclass
class WalkNetwork:
    graph: nx.Graph
    epsg: int
    edge_lines: list[LineString] = field(default_factory=list)
    edge_nodes: list[tuple[Any, Any]] = field(default_factory=list)
    edge_lengths: list[float] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    quality: dict[str, Any] = field(default_factory=dict)
    water_polygon_count: int = 0
    bridge_dataset_available: bool = False
    walk_speed_mps: float = DEFAULT_WALK_SPEED_MPS

    @property
    def available(self) -> bool:
        return bool(self.graph.number_of_edges() > 0 and self.edge_lines)
