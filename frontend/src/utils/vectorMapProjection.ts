/** Pure Web-Mercator world projection helpers for the built-in vector map. */
export interface ScreenPoint {
  x: number
  y: number
}

export const MIN_MAP_SCALE = 64
export const MAX_MAP_SCALE = 2 ** 32

export function lngLatToWorld(lng: number, lat: number): ScreenPoint {
  const x = (lng + 180) / 360
  const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat))
  const s = Math.sin((clampedLat * Math.PI) / 180)
  const y = 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)
  return { x, y }
}

export function worldToLngLat(wx: number, wy: number): [number, number] {
  const lng = wx * 360 - 180
  const lat = (2 * Math.atan(Math.exp((0.5 - wy) * 2 * Math.PI)) - Math.PI / 2) * (180 / Math.PI)
  return [lng, lat]
}

export function clampMapScale(value: number): number {
  return Math.max(MIN_MAP_SCALE, Math.min(MAX_MAP_SCALE, value))
}
