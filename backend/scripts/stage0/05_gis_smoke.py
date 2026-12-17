"""阶段 0-A-5：GIS 最小算子（点/面、buffer、intersection、area、投影）。"""
import geopandas as gpd
from shapely.geometry import Point, Polygon


def main() -> None:
    poly = Polygon([(113.9, 22.5), (113.91, 22.5), (113.91, 22.51), (113.9, 22.5)])
    print("=== GIS 最小算子 ===")
    print("面积（平方度，不可当平方米）:", poly.area)

    gdf = gpd.GeoDataFrame(geometry=[poly], crs="EPSG:4326").to_crs("EPSG:32650")
    area_m2 = gdf.geometry.area.iloc[0]
    print("面积（平方米）:", area_m2)

    buf = gdf.buffer(800)
    buf_area_m2 = buf.geometry.area.iloc[0]
    print("buffer 面积（平方米）:", buf_area_m2)

    inter = gdf.geometry.iloc[0].intersection(buf.geometry.iloc[0])
    inter_area = inter.area
    print("intersection 面积（平方米）:", inter_area)

    p = Point(113.93, 22.53)
    print("点坐标:", p.x, p.y)

    assert area_m2 > 0, "投影后面积应为正"
    assert buf_area_m2 > area_m2, "buffer 面积应大于原面"
    assert inter_area > 0, "intersection 面积应为正"
    print("[PASS] GIS 最小算子")


if __name__ == "__main__":
    main()