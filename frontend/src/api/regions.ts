import { apiGet, apiPost } from './http'
import type { CoordinateSystem, GeoJSONGeometry, RegionRecord, RegionType } from './types'

export function createDrawing(geometry: GeoJSONGeometry, coordinateSystem: CoordinateSystem): Promise<RegionRecord> {
  return apiPost<RegionRecord>('/regions/drawing', { geometry, coordinateSystem })
}

export function getRegion(regionId: string): Promise<RegionRecord> {
  return apiGet<RegionRecord>(`/regions/${encodeURIComponent(regionId)}/detail`)
}

export const REGION_TYPE_LABEL: Record<RegionType, string> = {
  ADMINISTRATIVE: '行政区',
  ADDRESS_BUFFER: '地址 + 半径',
  USER_DRAWING: '地图绘制',
}
