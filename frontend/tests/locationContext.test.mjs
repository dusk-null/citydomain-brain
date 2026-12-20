import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  browserGpsContext,
  isStaleLocationUpdate,
  mapLocationContext,
  normalizeSelectedLocation,
  requiresRealBrowserGps,
} from '../src/utils/locationContext.ts'

const NOW = 1_800_000_000_000
const POI = {
  coordinates: { longitude: 113.85361453, latitude: 35.30711007 },
  coordinateSystem: 'WGS84',
  source: 'MAP_POI',
  name: '新乡站',
  timestamp: NOW,
  accuracy: null,
  placeId: 'poi_1',
  requestId: 10,
}

test('only explicit real-GPS phrases force a fresh browser geolocation', () => {
  assert.equal(requiresRealBrowserGps('分析我真实当前位置2km内药店'), true)
  assert.equal(requiresRealBrowserGps('重新定位我现在的位置'), true)
  assert.equal(requiresRealBrowserGps('分析我现在所在的位置2km内药店'), true)
  assert.equal(requiresRealBrowserGps('分析当前位置2km内药店'), false)
  assert.equal(requiresRealBrowserGps('分析新乡站附近2km药店'), false)
  assert.equal(requiresRealBrowserGps('定位到郑州火车站'), false)
})

test('selected context validation enforces source, WGS84 bounds, accuracy, timestamp and place name', () => {
  const valid = normalizeSelectedLocation(POI, NOW)
  assert.equal(valid.source, 'MAP_POI')
  assert.equal(valid.name, '新乡站')
  assert.equal(valid.coordinates.longitude, 113.85361453)
  assert.equal(normalizeSelectedLocation({ ...POI, source: 'IP_LOCATION' }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, coordinateSystem: 'GCJ02' }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, coordinates: { longitude: 35.3, latitude: 113.9 } }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, name: '' }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, timestamp: NOW - 25 * 3600 * 1000 }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, timestamp: NOW + 3600 * 1000 }, NOW), null)
  assert.equal(normalizeSelectedLocation({ ...POI, accuracy: 22 }, NOW), null)
})

test('GPS context keeps browser source and accuracy; POI context never invents GPS accuracy', () => {
  const gps = browserGpsContext({ longitude: 114.0576, latitude: 35.301, accuracy: 22 }, 7, NOW)
  assert.equal(gps.source, 'BROWSER_GPS')
  assert.equal(gps.name, '我的真实位置')
  assert.equal(gps.accuracy, 22)
  assert.equal(normalizeSelectedLocation({ ...gps, accuracy: 30000 }, NOW), null)
  const poi = mapLocationContext(
    { longitude: 113.85361453, latitude: 35.30711007, locationName: '新乡站', locationSource: 'MAP_POI', accuracy: 22, placeId: 'p1' },
    9,
    NOW,
  )
  assert.equal(poi.source, 'MAP_POI')
  assert.equal(poi.name, '新乡站')
  assert.equal(poi.accuracy, null)
  assert.equal(poi.placeId, 'p1')
  assert.equal(poi.requestId, 9)
  const current = mapLocationContext(
    { longitude: 114.0576, latitude: 35.301, locationName: '我的真实位置', locationSource: 'BROWSER_GPS', accuracy: 22 },
    11,
    NOW,
  )
  assert.equal(current.source, 'BROWSER_GPS')
  assert.equal(current.accuracy, 22)
})

test('older asynchronous location responses cannot replace a newer selected context', () => {
  assert.equal(isStaleLocationUpdate(20, 19), true)
  assert.equal(isStaleLocationUpdate(20, 20), false)
  assert.equal(isStaleLocationUpdate(20, 21), false)
  assert.equal(isStaleLocationUpdate(null, 1), false)
})
