"""真实步行路网图、边吸附与道路距离覆盖矩阵。

与旧版 ``network.py`` 的辅助连通性诊断不同，本模块是路网优先选址的数据基础：
- 只保留允许步行的 OSM highway（foot/access 与可选 wheelchair 标签过滤高速/受限道路）；
- 边阻抗（等效步行米）= 几何长度 × 台阶/路面/坡度系数 + 过街等待按基准步速折算的等效米数，
  可按（车行口径）实时路况代理系数放大；
  坡度优先取 OSM incline 标签，无标签路段由可选 DEM 端点高差/边长估算（公共 DEM，非实测；
  短边/超阈值噪声/无 DEM 时按平地）；过街等待来自 OSM highway=crossing 节点（固定保守值，非实时配时）；
  实时路况为可选高德交通态势（机动车拥堵代理，非步行人流），未启用/失败时显式披露；
- 供需点投影到最近道路 *边*，而不是最近顶点；吸附连接距离单独记录并计入总距离；
- 保留 bridge/tunnel 标签；无 bridge/tunnel 标签却穿过水体多边形的边从步行网络排除；
- 不连通分量按 ≤ 阈值（默认 80 m）的最小节点间隙添加虚拟连接（``virtualGapBridge``，几何间隙，非真实道路），
  并披露条数与最大间隙；超过阈值的分量保持不连通，跨分量需求返回 ``CROSS_COMPONENT_UNREACHABLE`` 原因；
- 不可吸附/不可达点不计算伪步行距离，单独计数并在结果披露。

候选点仅是路网上的“潜在空间候选位置”，不代表可建设用地、产权或规划许可。
"""


from __future__ import annotations

from app.spatial.accessibility.walking_access import (
    compute_walking_accessibility,
    snap_points_to_network,
)
from app.spatial.accessibility.walking_builder import (
    build_walking_network,
)
from app.spatial.accessibility.walking_evaluation import (
    evaluate_walking_selection,
    generate_walking_candidate_seeds,
)
from app.spatial.accessibility.walking_model import (
    DEFAULT_DEM_MAX_SAMPLE_POINTS as DEFAULT_DEM_MAX_SAMPLE_POINTS,
)
from app.spatial.accessibility.walking_model import (
    DEFAULT_DEM_MIN_EDGE_LENGTH_METERS as DEFAULT_DEM_MIN_EDGE_LENGTH_METERS,
)
from app.spatial.accessibility.walking_model import (
    DEFAULT_GAP_BRIDGE_MAX_METERS as DEFAULT_GAP_BRIDGE_MAX_METERS,
)
from app.spatial.accessibility.walking_model import (
    DEFAULT_MAX_SNAP_METERS,
    DEFAULT_WALK_SPEED_MPS,
    WALKING_NETWORK_METHOD,
    WALKING_NETWORK_VERSION,
    SnapResult,
    WalkNetwork,
)
from app.spatial.accessibility.walking_model import (
    DEFAULT_TRAFFIC_MATCH_BUFFER_METERS as DEFAULT_TRAFFIC_MATCH_BUFFER_METERS,
)

__all__ = [
    "DEFAULT_MAX_SNAP_METERS",
    "DEFAULT_DEM_MAX_SAMPLE_POINTS",
    "DEFAULT_DEM_MIN_EDGE_LENGTH_METERS",
    "DEFAULT_GAP_BRIDGE_MAX_METERS",
    "DEFAULT_TRAFFIC_MATCH_BUFFER_METERS",
    "DEFAULT_WALK_SPEED_MPS",
    "SnapResult",
    "WALKING_NETWORK_METHOD",
    "WALKING_NETWORK_VERSION",
    "WalkNetwork",
    "build_walking_network",
    "compute_walking_accessibility",
    "evaluate_walking_selection",
    "generate_walking_candidate_seeds",
    "snap_points_to_network",
]
