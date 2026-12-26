import { describe, expect, it } from 'vitest'

import { AMAP_LINE_STYLES, AMAP_OVERLAY_Z_INDEX, AMAP_POLYGON_STYLES } from '@/utils/amapOverlayStyles'
import { clampMapScale, lngLatToWorld, worldToLngLat } from '@/utils/vectorMapProjection'

describe('map engine internal helpers', () => {
  it('round-trips WGS84 coordinates through the vector projection', () => {
    for (const [lng, lat] of [[116.4074, 39.9042], [113.939, 22.5315], [-73.98, 40.75]]) {
      const world = lngLatToWorld(lng, lat)
      const [outLng, outLat] = worldToLngLat(world.x, world.y)
      expect(outLng).toBeCloseTo(lng, 9)
      expect(outLat).toBeCloseTo(lat, 9)
    }
  })

  it('clamps vector zoom to stable limits without changing normal scale', () => {
    expect(clampMapScale(8_000_000)).toBe(8_000_000)
    expect(clampMapScale(1)).toBeGreaterThanOrEqual(64)
    expect(clampMapScale(1e20)).toBeLessThanOrEqual(2 ** 32)
  })

  it('keeps AMap style and z-index maps aligned for every overlay group', () => {
    expect(AMAP_OVERLAY_Z_INDEX.region).toBeLessThan(AMAP_OVERLAY_Z_INDEX.facilities)
    expect(AMAP_POLYGON_STYLES.region.strokeColor).toBe('#0f172a')
    expect(AMAP_LINE_STYLES.walking_slopes.strokeColor).toBe('#eab308')
    for (const key of ['region', 'coverage', 'uncovered_areas', 'candidate_service_areas', 'waterways']) {
      expect(AMAP_POLYGON_STYLES[key]).toBeTruthy()
    }
  })
})
