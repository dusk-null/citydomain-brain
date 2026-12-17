"""阶段 0-D：路网连通性、悬挂节点、河流两岸连通性、桥梁/隧道标签覆盖率。

只读本地 PBF，不依赖公共 Overpass。
输出用于判断“网络可达性是否进入 P0”。
"""
import sys
from pathlib import Path

STAGE0_DIR = Path(__file__).resolve().parent
if str(STAGE0_DIR) not in sys.path:
    sys.path.insert(0, str(STAGE0_DIR))

import networkx as nx
from pyrosm import OSM

PBF = Path(r"D:\project\citydomain-brain\backend\data\osm\guangdong-261207.osm.pbf")
# 后海/大沙河一带，含河流、桥梁、道路交叉
BBOX = [113.90, 22.50, 113.96, 22.56]


def main() -> None:
    assert PBF.exists(), f"PBF 不存在: {PBF}"

    osm = OSM(PBF, bounding_box=BBOX)

    # 1. 步行路网
    nodes, edges = osm.get_network(network_type="walking", nodes=True)
    print("=== 步行路网 ===")
    print("节点数:", len(nodes) if nodes is not None else 0)
    print("边数:", len(edges) if edges is not None else 0)
    assert edges is not None and len(edges) > 0, "未提取到步行边"

    # 2. 转 NetworkX 图并统计连通性
    G = osm.to_graph(nodes, edges, graph_type="networkx")
    print("\n=== NetworkX 图 ===")
    print("节点数:", G.number_of_nodes(), "边数:", G.number_of_edges())

    undirected = G.to_undirected()
    comps = list(nx.connected_components(undirected))
    comps_sorted = sorted(comps, key=len, reverse=True)
    print("\n=== 连通性 ===")
    print("连通分量数:", len(comps_sorted))
    print("最大分量节点数:", len(comps_sorted[0]) if comps_sorted else 0)
    if len(comps_sorted) > 1:
        print("前 5 个分量节点数:", [len(c) for c in comps_sorted[:5]])

    # 3. 悬挂节点（度为 1）
    degrees = dict(undirected.degree())
    dead_ends = [n for n, d in degrees.items() if d == 1]
    print("悬挂节点数:", len(dead_ends))

    # 4. 桥梁 / 隧道标签覆盖率
    bridge_ways = osm.get_data_by_custom_criteria(
        custom_filter={"bridge": True},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    tunnel_ways = osm.get_data_by_custom_criteria(
        custom_filter={"tunnel": True},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    print("\n=== 桥梁/隧道标签 ===")
    print("bridge 要素数:", 0 if bridge_ways is None else len(bridge_ways))
    print("tunnel 要素数:", 0 if tunnel_ways is None else len(tunnel_ways))
    if bridge_ways is not None and len(bridge_ways) > 0:
        print("bridge 标签值分布:", bridge_ways["bridge"].value_counts().to_dict())
    if tunnel_ways is not None and len(tunnel_ways) > 0:
        print("tunnel 标签值分布:", tunnel_ways["tunnel"].value_counts().to_dict())

    # 5. 水系
    water = osm.get_data_by_custom_criteria(
        custom_filter={"natural": ["water"]},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    print("\n=== 水系 ===")
    print("natural=water 要素数:", 0 if water is None else len(water))

    # 6. 结论提示
    print("\n=== 结论提示 ===")
    if len(comps_sorted) > 1:
        print(
            f"路网存在 {len(comps_sorted)} 个连通分量，最大分量覆盖 "
            f"{len(comps_sorted[0])}/{G.number_of_nodes()} 节点。"
        )
    else:
        print("路网单一连通分量。")
    if bridge_ways is None or len(bridge_ways) == 0:
        print("未发现 bridge 标签，跨河连通性证据不足，阶段 4 必须保守处理。")
    else:
        print("存在 bridge 标签，阶段 4 需验证图结构能否表达跨河连接。")
    print("请根据以上输出判断：网络可达性是否进入 P0。")


if __name__ == "__main__":
    main()