import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createPinia, setActivePinia } from 'pinia'

import { useMapStore } from '../src/stores/map.ts'

function freshStore() {
  setActivePinia(createPinia())
  return useMapStore()
}

test('map focus priority: explicit focus moves map, then region fit supersedes and clears it', () => {
  const map = freshStore()
  map.flyToLocation({ locationName: '新乡站', formattedAddress: '河南省新乡市卫滨区新乡站', longitude: 113.857, latitude: 35.304, zoom: 16 })
  assert.equal(map.focusLocation?.locationName, '新乡站')
  assert.equal(map.focusLocation?.operation, 'MAP_FLY_TO')
  assert.equal(map.focusLocation?.requestId, 1)
  assert.equal(map.fitRequest, 0)
  map.requestFit()
  assert.equal(map.focusLocation, null)
  assert.equal(map.fitRequest, 1)
})

test('a newer explicit map focus replaces an older one and invalid coordinates are ignored', () => {
  const map = freshStore()
  map.flyToLocation({ locationName: '新乡站', longitude: 113.857, latitude: 35.304, zoom: 16 })
  const firstId = map.focusLocation?.requestId
  map.flyToLocation({ locationName: '南山区', longitude: 113.925, latitude: 22.536, zoom: 16 })
  assert.equal(map.focusLocation?.locationName, '南山区')
  assert.ok((map.focusLocation?.requestId ?? 0) > (firstId ?? 0))
  map.flyToLocation({ locationName: '坏坐标', longitude: Number.NaN, latitude: 35, zoom: 16 })
  assert.equal(map.focusLocation?.locationName, '南山区')
})

test('sessionStorage restores explicit map focus after reload and clear removes it', () => {
  const data = new Map()
  globalThis.window = {
    sessionStorage: {
      getItem: (key) => (data.has(key) ? data.get(key) : null),
      setItem: (key, value) => data.set(key, String(value)),
      removeItem: (key) => data.delete(key),
    },
  }
  try {
    let map = freshStore()
    map.flyToLocation({ locationName: '新乡站', longitude: 113.857, latitude: 35.304, zoom: 16 })
    assert.equal(data.size, 1)
    map = freshStore()
    assert.equal(map.focusLocation?.locationName, '新乡站')
    assert.equal(map.focusLocation?.longitude, 113.857)
    map.requestFit()
    assert.equal(map.focusLocation, null)
    assert.equal(data.size, 0)
  } finally {
    delete globalThis.window
  }
})

test('reset clears map focus and restores default layers', () => {
  const map = freshStore()
  map.flyToLocation({ locationName: '新乡站', longitude: 113.857, latitude: 35.304, zoom: 16 })
  map.setLayerVisible('region', false)
  map.reset()
  assert.equal(map.focusLocation, null)
  assert.equal(map.isVisible('region'), true)
})
