import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/tasks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/tasks')>()
  return { ...actual, getLayerByUrl: vi.fn() }
})

import { getLayerByUrl } from '@/api/tasks'
import type { LayerMeta, LayerPayload, TaskRecord } from '@/api/types'
import { useTaskStore } from '@/stores/task'

const mockedGetLayer = vi.mocked(getLayerByUrl)

const LAYER_META: LayerMeta = {
  layerId: 'coverage',
  layerType: 'coverage',
  title: '现有服务覆盖区',
  source: 'MOCK',
  featureCount: 1,
  coordinateSystem: 'WGS84',
  coordinateSemantic: 'GeoJSON [longitude, latitude]',
  qualityStatus: 'GOOD',
  warnings: [],
  dataMode: 'MOCK',
  updatedAt: '2026-12-25T00:00:00Z',
  url: '/api/v1/tasks/task-1/layers/coverage',
}

const LAYER_PAYLOAD = {
  layerId: 'coverage',
  layerType: 'coverage',
  title: '现有服务覆盖区',
  geojson: { type: 'FeatureCollection', features: [] },
} as unknown as LayerPayload

function makeTask(overrides: Partial<TaskRecord> = {}): TaskRecord {
  return {
    taskId: 'task-1',
    sessionId: 'session-1',
    threadId: 'thread-1',
    status: 'RUNNING',
    applicationType: 'PHARMACY',
    regionId: 'region-1',
    userPrompt: '分析覆盖',
    requestedDataMode: 'MOCK',
    effectiveDataMode: 'MOCK',
    currentStage: 'DATA_ACQUISITION',
    progress: 20,
    createdAt: '2026-12-25T00:00:00Z',
    updatedAt: '2026-12-25T00:00:00Z',
    warnings: [],
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  mockedGetLayer.mockReset()
})

describe('task store 图层按需加载', () => {
  it('第一次加载后缓存 payload，重复调用不再发请求', async () => {
    mockedGetLayer.mockResolvedValue(LAYER_PAYLOAD)
    const store = useTaskStore()
    store.taskId = 'task-1'
    store.layersMeta = [LAYER_META]

    await store.ensureLayer('coverage')
    expect(mockedGetLayer).toHaveBeenCalledTimes(1)
    expect(mockedGetLayer).toHaveBeenCalledWith('/api/v1/tasks/task-1/layers/coverage')
    expect(store.layerPayloads.coverage).toEqual(LAYER_PAYLOAD)
    expect(store.isLayerLoading('coverage')).toBe(false)

    await store.ensureLayer('coverage')
    expect(mockedGetLayer).toHaveBeenCalledTimes(1)
  })

  it('加载期间标记 loading，失败时记录 layerErrors 并清理 loading', async () => {
    let rejectLayer: (reason?: unknown) => void = () => {}
    mockedGetLayer.mockReturnValue(
      new Promise((_resolve, reject) => {
        rejectLayer = reject
      }),
    )
    const store = useTaskStore()
    store.taskId = 'task-1'
    store.layersMeta = [LAYER_META]

    const pending = store.ensureLayer('coverage')
    expect(store.isLayerLoading('coverage')).toBe(true)
    // 加载中重复调用直接忽略
    await store.ensureLayer('coverage')
    expect(mockedGetLayer).toHaveBeenCalledTimes(1)

    rejectLayer(new Error('图层服务不可用'))
    await pending
    expect(store.isLayerLoading('coverage')).toBe(false)
    expect(store.layerPayloads.coverage).toBeUndefined()
    expect(store.layerErrors.coverage).toContain('图层服务不可用')
  })

  it('没有任务、没有对应元数据或图层已加载时不发请求', async () => {
    const store = useTaskStore()
    await store.ensureLayer('coverage')
    expect(mockedGetLayer).not.toHaveBeenCalled()

    store.taskId = 'task-1'
    await store.ensureLayer('coverage')
    expect(mockedGetLayer).not.toHaveBeenCalled()

    store.layersMeta = [LAYER_META]
    store.layerPayloads = { coverage: LAYER_PAYLOAD }
    await store.ensureLayer('coverage')
    expect(mockedGetLayer).not.toHaveBeenCalled()
  })

  it('任务切换后到达的旧图层响应不写入新任务状态', async () => {
    let resolveLayer: (value: LayerPayload) => void = () => {}
    mockedGetLayer.mockReturnValue(
      new Promise((resolve) => {
        resolveLayer = resolve
      }),
    )
    const store = useTaskStore()
    store.taskId = 'task-1'
    store.layersMeta = [LAYER_META]

    const pending = store.ensureLayer('coverage')
    store.taskId = 'task-2'
    resolveLayer(LAYER_PAYLOAD)
    await pending
    expect(store.layerPayloads.coverage).toBeUndefined()
    expect(store.isLayerLoading('coverage')).toBe(false)
  })
})

describe('task store 数据模式判定', () => {
  it('effectiveDataMode 为 MOCK 时 isMock 为 true', () => {
    const store = useTaskStore()
    store.task = makeTask({ effectiveDataMode: 'MOCK' })
    expect(store.isMock).toBe(true)
    expect(store.effectiveMode).toBe('MOCK')
  })

  it('REAL 任务被降级为 MOCK 时 isMock 为 true', () => {
    const store = useTaskStore()
    store.task = makeTask({
      effectiveDataMode: 'REAL',
      dataModeFallback: { fallbackApplied: true, requestedDataMode: 'REAL', effectiveDataMode: 'MOCK', reason: 'x' } as never,
    })
    expect(store.isMock).toBe(true)
    expect(store.effectiveMode).toBe('REAL')
  })

  it('终态与进行中状态判定', () => {
    const store = useTaskStore()
    store.task = makeTask({ status: 'RUNNING' })
    expect(store.isActive).toBe(true)
    expect(store.isTerminal).toBe(false)
    store.task = makeTask({ status: 'COMPLETED' })
    expect(store.isActive).toBe(false)
    expect(store.isTerminal).toBe(true)
  })
})
