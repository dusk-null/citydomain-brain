import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import { gcj02ToWgs84, wgs84ToGcj02 } from '../src/utils/amapCoords.ts'
import {
  BROWSER_GEOLOCATION_SOURCE,
  isUserLocationPrompt,
  MAX_ACCEPTABLE_LOCATION_ACCURACY_METERS,
  normalizeBrowserLocation,
  requestBrowserLocation,
} from '../src/utils/geolocation.ts'

const XINXIANG = { longitude: 113.926, latitude: 35.302 }

function fakeGeolocationImpl(result) {
  const calls = []
  return {
    calls,
    getCurrentPosition(success, error, options) {
      calls.push(options)
      if (result.error) error?.(result.error)
      else success({ coords: result.coords, timestamp: result.timestamp ?? 1700000000000 })
    },
  }
}

test('user location phrases include 以我为中心 and do not capture address searches', () => {
  assert.equal(isUserLocationPrompt('以我为中心，附近 2km 的药店分布'), true)
  assert.equal(isUserLocationPrompt('以我为中心附近2000米药店'), true)
  assert.equal(isUserLocationPrompt('帮我分析我当前位置1km的药店'), true)
  assert.equal(isUserLocationPrompt('分析深圳市南山区药店覆盖，推荐 2 家'), false)
  assert.equal(isUserLocationPrompt('在深圳大学附近 1 公里内分析药店覆盖'), false)
})

test('browser geolocation success uses Xinxiang coordinates with explicit source and WGS84 metadata', async () => {
  const geo = fakeGeolocationImpl({ coords: { ...XINXIANG, accuracy: 22 }, timestamp: 1700000000000 })
  const result = await requestBrowserLocation(geo)
  assert.equal(result.ok, true)
  assert.deepEqual(
    { longitude: result.location.longitude, latitude: result.location.latitude, accuracy: result.location.accuracy },
    { ...XINXIANG, accuracy: 22 },
  )
  assert.equal(result.location.source, BROWSER_GEOLOCATION_SOURCE)
  assert.equal(result.location.timestamp, 1700000000000)
  assert.deepEqual(geo.calls[0], { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 })
  assert.equal(result.location.latitude < 90 && result.location.latitude > 30, true)
  assert.equal(result.location.longitude > 100 && result.location.longitude < 120, true)
})

test('browser geolocation permission denied, timeout and unavailable produce explicit failures', async () => {
  for (const [code, expected] of [
    [1, 'PERMISSION_DENIED'],
    [2, 'POSITION_UNAVAILABLE'],
    [3, 'TIMEOUT'],
  ]) {
    const result = await requestBrowserLocation(fakeGeolocationImpl({ error: { code, message: 'test' } }))
    assert.equal(result.ok, false)
    assert.equal(result.code, expected)
    assert.equal(result.message.length > 0, true)
  }
  const unsupported = await requestBrowserLocation(null)
  assert.equal(unsupported.ok, false)
  assert.equal(unsupported.code, 'UNSUPPORTED')
})

test('coarse network/IP-like accuracy and invalid coordinate order/range are rejected', () => {
  assert.equal(MAX_ACCEPTABLE_LOCATION_ACCURACY_METERS, 5000)
  const coarse = normalizeBrowserLocation({ ...XINXIANG, accuracy: 30000 })
  assert.equal(coarse.ok, false)
  assert.equal(coarse.code, 'ACCURACY_TOO_COARSE')
  const swapped = normalizeBrowserLocation({ longitude: 35.302, latitude: 113.926, accuracy: 20 })
  assert.equal(swapped.ok, false)
  assert.equal(swapped.code, 'INVALID_COORDINATES')
  const nan = normalizeBrowserLocation({ longitude: Number.NaN, latitude: 35.302, accuracy: 20 })
  assert.equal(nan.ok, false)
  const negativeAccuracy = normalizeBrowserLocation({ ...XINXIANG, accuracy: -1 })
  assert.equal(negativeAccuracy.ok, false)
})

test('fresh requests use maximumAge 0 and never return an old cached position', async () => {
  const values = [
    { longitude: 113.926, latitude: 35.302, accuracy: 25 },
    { longitude: 114.06, latitude: 35.299, accuracy: 18 },
  ]
  let index = 0
  const calls = []
  const geo = {
    getCurrentPosition(success, _error, options) {
      calls.push(options)
      success({ coords: values[index++], timestamp: Date.now() })
    },
  }
  const first = await requestBrowserLocation(geo)
  const second = await requestBrowserLocation(geo)
  assert.equal(first.location.longitude, 113.926)
  assert.equal(second.location.longitude, 114.06)
  assert.equal(calls.length, 2)
  assert.equal(calls.every((item) => item.maximumAge === 0 && item.enableHighAccuracy === true), true)
})

test('WGS84/GCJ02 shift roundtrip for Xinxiang stays near the device point and does not jump cities', () => {
  const [lng, lat] = wgs84ToGcj02(XINXIANG.longitude, XINXIANG.latitude)
  assert.equal(Math.abs(lng - XINXIANG.longitude) < 0.02, true)
  assert.equal(Math.abs(lat - XINXIANG.latitude) < 0.02, true)
  const [backLng, backLat] = gcj02ToWgs84(lng, lat)
  assert.equal(Math.abs(backLng - XINXIANG.longitude) < 1e-5, true)
  assert.equal(Math.abs(backLat - XINXIANG.latitude) < 1e-5, true)
})

test('map geolocation no longer wires AMap IP geolocation fallback', () => {
  const map = readFileSync(new URL('../src/components/map/AMapMapCanvas.vue', import.meta.url), 'utf8')
  assert.equal(map.includes('AMap.Geolocation'), false)
  assert.equal(map.includes('noIpLocate'), false)
  assert.equal(map.includes('geolocationStore.ensurePosition'), true)
  const vector = readFileSync(new URL('../src/components/map/VectorMapCanvas.vue', import.meta.url), 'utf8')
  assert.equal(vector.includes('geolocationStore.ensurePosition'), true)
})
