"""阶段 0-A-6 / 0-B-4：本地 PBF 读取路网、道路、水系。"""
from pathlib import Path

from pyrosm import OSM

PBF = Path(r"D:\project\citydomain-brain\backend\data\osm\guangdong-261207.osm.pbf")
BBOX = [113.87, 22.47, 114.015, 22.565]  # 南山/后海一带


def main() -> None:
    assert PBF.exists(), f"PBF 不存在：{PBF}"
    osm = OSM(PBF, bounding_box=BBOX)

    nodes, edges = osm.get_network(network_type="walking", nodes=True)
    print("=== 本地 PBF 路网 ===")
    print("节点数量:", len(nodes) if nodes is not None else 0)
    print("边数量:", len(edges) if edges is not None else 0)

    roads = osm.get_data_by_custom_criteria(
        custom_filter={"highway": True},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    water = osm.get_data_by_custom_criteria(
        custom_filter={"natural": ["water"]},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    print("道路要素数量:", 0 if roads is None else len(roads))
    print("水系要素数量:", 0 if water is None else len(water))

    assert edges is not None and len(edges) > 0, "未提取到步行边"
    assert roads is not None and len(roads) > 0, "未提取到道路"
    assert water is not None and len(water) > 0, "未提取到水系"
    print("[PASS] 本地 PBF 路网、道路与水系")


if __name__ == "__main__":
    main()