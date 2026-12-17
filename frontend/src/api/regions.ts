import { apiPost } from './http'
import type { CoordinateSystem, GeocodeResult, GeoJSONGeometry, RegionRecord, RegionType } from './types'

export function geocode(address: string, city?: string): Promise<GeocodeResult> {
  return apiPost<GeocodeResult>('/regions/geocode', { address, city: city || undefined })
}

export function createAdministrative(payload: {
  name: string
  city?: string
  level: 'DISTRICT' | 'CITY' | 'PROVINCE'
}): Promise<RegionRecord> {
  return apiPost<RegionRecord>('/regions/administrative', payload)
}

export function createAddressBuffer(payload: {
  address: string
  city?: string
  radiusMeters: number
}): Promise<RegionRecord> {
  return apiPost<RegionRecord>('/regions/address-buffer', payload)
}

export function createDrawing(geometry: GeoJSONGeometry, coordinateSystem: CoordinateSystem): Promise<RegionRecord> {
  return apiPost<RegionRecord>('/regions/drawing', { geometry, coordinateSystem })
}

export const REGION_TYPE_LABEL: Record<RegionType, string> = {
  ADMINISTRATIVE: '行政区',
  ADDRESS_BUFFER: '地址 + 半径',
  USER_DRAWING: '地图绘制',
}
