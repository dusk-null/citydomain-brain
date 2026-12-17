import assert from 'node:assert/strict'
import { test } from 'node:test'

import { gcj02ToWgs84, wgs84ToGcj02 } from '../src/utils/amapCoords.ts'

const SAMPLES = [
  [113.93, 22.53],
  [116.3975, 39.9087],
  [121.4737, 31.2304],
]

function distMeters(lon1, lat1, lon2, lat2) {
  const rad = Math.PI / 180
  const dLat = (lat2 - lat1) * rad
  const dLon = (lon2 - lon1) * rad
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2
  return 2 * 6371000 * Math.asin(Math.sqrt(a))
}

for (const [lng, lat] of SAMPLES) {
  test(`frontend WGS84→GCJ02→WGS84 roundtrip within 1m at ${lng},${lat}`, () => {
    const [gLng, gLat] = wgs84ToGcj02(lng, lat)
    const [wLng, wLat] = gcj02ToWgs84(gLng, gLat)
    assert.ok(distMeters(lng, lat, wLng, wLat) < 1.0)
    assert.ok(distMeters(lng, lat, gLng, gLat) > 100)
    assert.ok(distMeters(lng, lat, gLng, gLat) < 1000)
  })
}

test('frontend GCJ02 conversion leaves outside-China coordinates unchanged', () => {
  assert.deepEqual(wgs84ToGcj02(2.3522, 48.8566), [2.3522, 48.8566])
  assert.deepEqual(gcj02ToWgs84(2.3522, 48.8566), [2.3522, 48.8566])
})

test('frontend conversion is deterministic and never doubly offsets WGS84 input', () => {
  const first = wgs84ToGcj02(113.93, 22.53)
  const second = wgs84ToGcj02(113.93, 22.53)
  assert.deepEqual(first, second)
  const gcjAgain = wgs84ToGcj02(first[0], first[1])
  assert.ok(distMeters(first[0], first[1], gcjAgain[0], gcjAgain[1]) > 50)
})
