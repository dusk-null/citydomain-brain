"""路网图连通性诊断（NetworkX 纯函数部分，可脱离 OSM 单独测试）。

注意：本模块只做连通性诊断统计，不对外宣称网络可达性覆盖。
只在图结构存在真实边时连通；几何距离近不会产生跨河连接。
桥梁/隧道标签缺失只能说明“证据不足”，不能推断现实中没有桥梁。
"""

from __future__ import annotations

from collections.abc import Iterable

import networkx as nx


def build_undirected_graph(nodes: Iterable, edges: Iterable[tuple]) -> nx.Graph:
    """用节点与边构造无向多重图（重复边/多属性保留）。"""
    graph = nx.Graph()
    for node in nodes:
        graph.add_node(node)
    for edge in edges:
        u, v = edge[0], edge[1]
        graph.add_edge(u, v)
    return graph


def analyze_network_graph(graph: nx.Graph) -> dict:
    """计算连通分量、最大分量占比、悬挂节点等诊断指标。"""
    if graph.number_of_nodes() == 0:
        return {
            "available": False,
            "status": "INSUFFICIENT",
            "nodeCount": 0,
            "edgeCount": 0,
            "connectedComponentCount": 0,
            "largestComponentNodes": 0,
            "largestComponentRatio": 0.0,
            "deadEndCount": 0,
            "deadEndRatio": 0.0,
            "isolatedNodeCount": 0,
            "warnings": ["路网图为空，无法进行连通性诊断"],
        }
    if graph.is_directed():
        undirected = graph.to_undirected()
    else:
        undirected = graph.copy()
    nodes = undirected.number_of_nodes()
    components = list(nx.connected_components(undirected))
    largest = max(len(c) for c in components) if components else 0
    degrees = dict(undirected.degree())
    dead_ends = [n for n, d in degrees.items() if d == 1]
    isolated = [n for n, d in degrees.items() if d == 0]
    warnings: list[str] = []
    if len(components) > 1:
        warnings.append(f"路网存在 {len(components)} 个连通分量，最大分量覆盖 {largest}/{nodes} 个节点；跨分量不可达")
    dead_ratio = len(dead_ends) / nodes
    if dead_ratio > 0.1:
        warnings.append(f"悬挂节点占比 {dead_ratio:.1%}，路网末端/断裂可能影响可达性判断")
    status = "GOOD" if len(components) == 1 and dead_ratio <= 0.25 else "DEGRADED"
    return {
        "available": True,
        "status": status,
        "nodeCount": nodes,
        "edgeCount": undirected.number_of_edges(),
        "connectedComponentCount": len(components),
        "largestComponentNodes": largest,
        "largestComponentRatio": round(largest / nodes, 6),
        "deadEndCount": len(dead_ends),
        "deadEndRatio": round(dead_ratio, 6),
        "isolatedNodeCount": len(isolated),
        "warnings": warnings,
    }
