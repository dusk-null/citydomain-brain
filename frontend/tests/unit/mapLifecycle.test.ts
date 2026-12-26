import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useGeolocationStore } from '@/stores/geolocation'

const loader = vi.hoisted(() => ({ loadAmapJsApi: vi.fn() }))

vi.mock('@/utils/amapLoader', () => ({
  loadAmapJsApi: loader.loadAmapJsApi,
  errorMessage: (error: unknown) => (error instanceof Error ? error.message : String(error)),
}))

import AMapMapCanvas from '@/components/map/AMapMapCanvas.vue'

function createFakeAmap(options: { deferPlugin?: boolean } = {}) {
  const pluginCallbacks: Array<() => void> = []
  const map = {
    on: vi.fn(),
    off: vi.fn(),
    add: vi.fn(),
    remove: vi.fn(),
    getZoom: vi.fn(() => 12),
    setZoom: vi.fn(),
    setBounds: vi.fn(),
    setZoomAndCenter: vi.fn(),
    lngLatToContainer: vi.fn(() => ({ getX: () => 0, getY: () => 0 })),
    resize: vi.fn(),
    destroy: vi.fn(),
  }
  const mouseTool = {
    on: vi.fn(),
    off: vi.fn(),
    close: vi.fn(),
    rectangle: vi.fn(),
    polygon: vi.fn(),
  }
  const MapClass = vi.fn(function () {
    return map
  })
  const MouseToolClass = vi.fn(function () {
    return mouseTool
  })
  const api = {
    Map: MapClass,
    MouseTool: MouseToolClass,
    Bounds: class {},
    LngLat: class {},
    plugin: vi.fn((_names: string[], callback: () => void) => {
      if (options.deferPlugin) pluginCallbacks.push(callback)
      else callback()
    }),
  }
  return { api, map, mouseTool, MapClass, MouseToolClass, pluginCallbacks }
}

async function mountAmap() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', name: 'workspace', component: { template: '<div />' } }],
  })
  await router.push('/')
  await router.isReady()
  const geolocation = useGeolocationStore()
  vi.spyOn(geolocation, 'ensurePosition').mockResolvedValue(null)
  const wrapper = mount(AMapMapCanvas, {
    props: { amapKey: 'test-key', securityCode: 'test-code' },
    global: { plugins: [pinia, router] },
  })
  return { wrapper, geolocation }
}

beforeEach(() => {
  loader.loadAmapJsApi.mockReset()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('AMapMapCanvas lifecycle', () => {
  it('does not construct a map when unmounted before the SDK load resolves', async () => {
    let resolveLoad: (api: unknown) => void = () => {}
    loader.loadAmapJsApi.mockReturnValue(new Promise((resolve) => { resolveLoad = resolve }))
    const { wrapper } = await mountAmap()
    await Promise.resolve()
    wrapper.unmount()
    const fake = createFakeAmap()
    resolveLoad(fake.api)
    await flushPromises()
    expect(fake.MapClass).not.toHaveBeenCalled()
  })

  it('releases listeners and ignores a late MouseTool callback after unmount', async () => {
    const fake = createFakeAmap({ deferPlugin: true })
    loader.loadAmapJsApi.mockResolvedValue(fake.api)
    const { wrapper } = await mountAmap()
    await flushPromises()
    expect(fake.MapClass).toHaveBeenCalledTimes(1)
    expect(fake.map.on.mock.calls.map((call) => call[0])).toEqual(expect.arrayContaining(['mousemove', 'mouseout', 'zoomend']))
    expect(fake.MouseToolClass).not.toHaveBeenCalled()

    wrapper.unmount()
    expect(fake.map.destroy).toHaveBeenCalledTimes(1)
    expect(fake.map.off.mock.calls.map((call) => call[0])).toEqual(expect.arrayContaining(['mousemove', 'mouseout', 'zoomend']))

    // Simulate AMap's delayed plugin callback racing with component teardown.
    for (const callback of fake.pluginCallbacks) callback()
    await flushPromises()
    expect(fake.MouseToolClass).not.toHaveBeenCalled()
    expect(fake.map.resize).not.toHaveBeenCalled()
  })

  it('closes MouseTool, removes its draw listener and destroys the map on normal unmount', async () => {
    const fake = createFakeAmap()
    loader.loadAmapJsApi.mockResolvedValue(fake.api)
    const { wrapper } = await mountAmap()
    await flushPromises()
    expect(fake.MouseToolClass).toHaveBeenCalledTimes(1)
    expect(fake.mouseTool.on).toHaveBeenCalledWith('draw', expect.any(Function))

    wrapper.unmount()
    expect(fake.mouseTool.close).toHaveBeenCalledWith(true)
    expect(fake.mouseTool.off).toHaveBeenCalledWith('draw', expect.any(Function))
    expect(fake.map.destroy).toHaveBeenCalledTimes(1)
  })
})
