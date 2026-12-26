import { flushPromises, shallowMount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getAgentSessionHistory: vi.fn(),
  chatWithAgentStream: vi.fn(),
}))

vi.mock('@/api/agent', () => ({
  getAgentSessionHistory: mocks.getAgentSessionHistory,
  chatWithAgentStream: mocks.chatWithAgentStream,
}))

import { useAgentStore } from '@/stores/agent'
import { useRegionStore } from '@/stores/region'
import WorkspaceView from '@/views/WorkspaceView.vue'

function makeRegion(regionId: string, regionType: string) {
  return {
    regionId,
    regionType,
    name: `区域 ${regionId}`,
    geometryType: 'Polygon',
    geometry: { type: 'Polygon', coordinates: [[[113.9, 22.5], [113.91, 22.5], [113.91, 22.51], [113.9, 22.5]]] },
    bbox: [113.9, 22.5, 113.91, 22.51],
    coordinateSystem: 'WGS84',
    areaSquareMeters: 10000,
    centroid: [113.905, 22.505],
    vertexCount: 4,
    warnings: [],
    transformationApplied: [],
    repairOperations: [],
    source: 'TEST',
    createdAt: '2026-12-26T00:00:00Z',
  } as never
}

async function mountWorkspace() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/workspace', name: 'workspace', component: { template: '<div />' } },
      { path: '/tasks/:taskId', name: 'task', component: { template: '<div />' } },
    ],
  })
  await router.push('/workspace')
  await router.isReady()
  const wrapper = shallowMount(WorkspaceView, { global: { plugins: [pinia, router] } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  mocks.getAgentSessionHistory.mockReset().mockResolvedValue({
    sessionId: 'session_test',
    hasSession: false,
    messages: [],
    messageCount: 0,
    totalMessages: 0,
    truncated: false,
    latestTurnAudit: null,
    turnCount: 0,
    lastTaskId: null,
    updatedAt: null,
    chatSummary: null,
  })
  mocks.chatWithAgentStream.mockReset()
  sessionStorage.clear()
})

describe('历史回看只读恢复区域 setCurrentForViewing', () => {
  it('只标记本次回看区域，常规 setCurrent/clear 清除标记', async () => {
    await mountWorkspace()
    const region = useRegionStore()
    const a = makeRegion('region_a', 'ADDRESS_BUFFER')
    const b = makeRegion('region_b', 'ADDRESS_BUFFER')

    region.setCurrentForViewing(a)
    expect(region.current?.regionId).toBe('region_a')
    expect(region.isViewingRestore('region_a')).toBe(true)
    expect(region.isViewingRestore('region_b')).toBe(false)

    region.setCurrent(b)
    expect(region.isViewingRestore('region_a')).toBe(false)
    expect(region.isViewingRestore('region_b')).toBe(false)

    region.setCurrentForViewing(b)
    region.clear()
    expect(region.isViewingRestore('region_b')).toBe(false)
  })

  it('第一次回看绘制类历史任务不会生成“待确认绘图”卡（原来会要求再确认一次）', async () => {
    await mountWorkspace()
    const region = useRegionStore()
    const agent = useAgentStore()
    region.setCurrentForViewing(makeRegion('region_hist_draw', 'USER_DRAWING'))
    await nextTick()
    await flushPromises()
    expect(agent.pendingDrawingRegion).toBeNull()

    // 真实在地图上新画一个区域（常规 setCurrent）仍应进入待确认流程。
    region.setCurrent(makeRegion('region_new_draw', 'USER_DRAWING'))
    await nextTick()
    await flushPromises()
    expect(agent.pendingDrawingRegion?.regionId).toBe('region_new_draw')
  })

  it('第一次回看地址缓冲类历史任务不会触发“使用当前选中的区域”重新解析', async () => {
    await mountWorkspace()
    const region = useRegionStore()
    region.setCurrentForViewing(makeRegion('region_hist_buffer', 'ADDRESS_BUFFER'))
    await nextTick()
    await flushPromises()
    expect(mocks.chatWithAgentStream).not.toHaveBeenCalled()
  })
})
