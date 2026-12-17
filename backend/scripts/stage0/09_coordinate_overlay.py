"""阶段 0-C：AMap POI 转换后与 OSM 道路叠加，计算误差。

说明：
- 高德 place/text 不保证返回 bbox 内的 POI，同名机构可能在其他区。
- 因此先打印每个 POI 的名称/地址/坐标/是否在 bbox 内，
  再只用 bbox 内 POI 计算“到最近道路”的距离。
- bbox 内样本不足 3 个时，只报告、不硬断言，避免误判坐标转换。
"""
import os
import sys
from pathlib import Path

STAGE0_DIR = Path(__file__).resolve().parent
if str(STAGE0_DIR) not in sys.path:
    sys.path.insert(0, str(STAGE0_DIR))

BACKEND_ROOT = STAGE0_DIR.parents[1]

import geopandas as gpd
import httpx
from dotenv import load_dotenv
from app.spatial.coordinate.gcj02 import gcj02_to_wgs84
from pyproj import Transformer
from pyrosm import OSM
from shapely.geometry import Point

load_dotenv(BACKEND_ROOT / ".env")

KEY = os.environ.get("AMAP_WEB_SERVICE_KEY", "")
PBF = Path(r"D:\project\citydomain-brain\backend\data\osm\guangdong-261207.osm.pbf")
BBOX = [113.87, 22.47, 114.015, 22.565]  # [min_lng, min_lat, max_lng, max_lat]
TOLERANCE_M = 50.0
MIN_SAMPLES = 3


def fetch_amap_poi(keyword: str, city: str, offset: int = 20) -> list[dict]:
    url = "https://restapi.amap.com/v3/place/text"
    with httpx.Client(timeout=15) as client:
        r = client.get(
            url,
            params={"key": KEY, "keywords": keyword, "city": city, "offset": offset, "page": 1},
        )
        r.raise_for_status()
        data = r.json()
    assert data.get("status") == "1", f"AMap 失败: {data}"
    items = []
    for poi in data.get("pois", []):
        loc = poi.get("location")
        if not loc or "," not in loc:
            continue
        lng_s, lat_s = loc.split(",")
        items.append(
            {
                "name": poi.get("name", ""),
                "address": poi.get("address", ""),
                "lng": float(lng_s),
                "lat": float(lat_s),
            }
        )
    return items


def in_bbox(lng: float, lat: float, bbox: list[float]) -> bool:
    return bbox[0] <= lng <= bbox[2] and bbox[1] <= lat <= bbox[3]


def main() -> None:
    assert KEY, "AMAP_WEB_SERVICE_KEY 未设置"
    assert PBF.exists(), f"PBF 不存在: {PBF}"

    items = fetch_amap_poi("深圳大学", "深圳市")
    print(f"=== 高德返回 POI 数: {len(items)} ===")
    for i, it in enumerate(items):
        lng_w, lat_w = gcj02_to_wgs84(it["lng"], it["lat"])
        flag = in_bbox(lng_w, lat_w, BBOX)
        print(
            f"[{i}] {it['name']} | {it['address']} | "
            f"gcj=({it['lng']:.6f},{it['lat']:.6f}) "
            f"wgs=({lng_w:.6f},{lat_w:.6f}) in_bbox={flag}"
        )

    # 只保留 bbox 内 POI
    inside = []
    for it in items:
        lng_w, lat_w = gcj02_to_wgs84(it["lng"], it["lat"])
        if in_bbox(lng_w, lat_w, BBOX):
            inside.append((it["name"], lng_w, lat_w))
    print(f"\n=== bbox 内 POI 数: {len(inside)} ===")
    for name, lng_w, lat_w in inside:
        print(f"{name} wgs=({lng_w:.6f},{lat_w:.6f})")

    if not inside:
        print("[WARN] bbox 内没有 POI，跳过道路距离计算。")
        return

    osm = OSM(PBF, bounding_box=BBOX)
    roads = osm.get_data_by_custom_criteria(
        custom_filter={"highway": True},
        keep_nodes=False,
        keep_ways=True,
        keep_relations=False,
    )
    if roads is None or len(roads) == 0:
        print("[WARN] bbox 内没有道路要素，跳过误差计算。")
        return

    roads_gdf = gpd.GeoDataFrame(roads, geometry="geometry", crs="EPSG:4326")
    roads_m = roads_gdf.to_crs("EPSG:32650")
    transformer = Transformer.from_crs("EPSG:4326", "EPSG:32650", always_xy=True)

    print("\n=== bbox 内 POI 到最近道路距离 ===")
    errors = []
    for name, lng_w, lat_w in inside:
        x, y = transformer.transform(lng_w, lat_w)
        dist = float(roads_m.geometry.distance(Point(x, y)).min())
        errors.append(dist)
        print(f"{name}: {dist:.2f} m")

    max_err = max(errors)
    mean_err = sum(errors) / len(errors)
    print(f"\nmax={max_err:.2f} m, mean={mean_err:.2f} m, tolerance={TOLERANCE_M} m, n={len(errors)}")

    if len(errors) < MIN_SAMPLES:
        print(f"[WARN] bbox 内样本仅 {len(errors)} 个，少于 {MIN_SAMPLES}，只报告不硬断言。")
        return

    # POI 可能离路几十米，容差按 50 m 作为链路合理性检查；
    # 精确坐标误差以 test_coordinate.py 的控制点往返测试为准。
    if max_err <= TOLERANCE_M:
        print("[PASS] 坐标叠加误差在容差内")
    else:
        print(
            f"[WARN] max={max_err:.2f} m 超过容差 {TOLERANCE_M} m。"
            "请检查是否有 POI 落在无道路的园区/建筑内部，"
            "或改用已知控制点做精确误差验证。"
        )


if __name__ == "__main__":
    main()