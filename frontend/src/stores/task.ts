import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { KNOWN_EVENT_TYPE_SET, TERMINAL_EVENT_TYPES } from '@/api/events'
import { ApiError, apiAuthHeaders, apiErrorMessage, toApiError } from '@/api/http'
import {
  cancelTask as apiCancelTask,
  getCandidates,
  getLayerByUrl,
  getLayers,
  getResult,
  getTask,
  submitClarification as apiSubmitClarification,
} from '@/api/tasks'
import type {
  AnalysisResult,
  CandidatePayload,
  DataModeFallback,
  EffectiveDataMode,
  EventEnvelope,
  LayerMeta,
  LayerPayload,
  TaskRecord,
  TaskStatus,
} from '@/api/types'
import { parseSseBuffer } from '@/utils/sse'
import { buildTaskStreamHeaders, isAuthFailureCode, registerTaskEvent, shouldReconnectTaskStream } from '@/utils/taskStream'

export type StreamState = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'paused' | 'closed'

const TERMINAL_TASK_STATUSES: ReadonlySet<TaskStatus> = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])

function statusIsTerminal(status: TaskStatus | undefined | null): boolean {
  return status ? TERMINAL_TASK_STATUSES.has(status) : false
}

export const useTaskStore = defineStore('task', () => {
  const taskId = ref<string | null>(null)
  const task = ref<TaskRecord | null>(null)
  const events = ref<EventEnvelope[]>([])
  const unknownEvents = ref<Array<{ eventId: string; eventType: string; timestamp: string }>>([])
  const diagnostics = ref<string[]>([])
  const streamState = ref<StreamState>('idle')
  const reconnectAttempt = ref(0)
  const error = ref<string | null>(null)
  const actionError = ref<string | null>(null)
  const loading = ref(false)
  const loadingResult = ref(false)
  const result = ref<AnalysisResult | null>(null)
  const candidates = ref<CandidatePayload | null>(null)
  const layersMeta = ref<LayerMeta[]>([])
  const layerPayloads = ref<Record<string, LayerPayload>>({})
  const loadingLayers = ref<string[]>([])
  const layerErrors = ref<Record<string, string>>({})

  // 非响应式流控制状态（每个 store 实例独立）
  let seenEventIds = new Set<string>()
  let lastEventId: string | null = null
  let abortController: AbortController | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let intentionalClose = true
  let finalizeSequence = 0

  const isTerminal = computed(() => statusIsTerminal(task.value?.status))
  const isActive = computed(
    () => task.value?.status === 'QUEUED' || task.value?.status === 'RUNNING',
  )
  const waitingClarification = computed(() => task.value?.status === 'WAITING_CLARIFICATION')
  const isMock = computed(
    () =>
      task.value?.effectiveDataMode === 'MOCK' ||
      result.value?.dataMode?.effectiveDataMode === 'MOCK' ||
      task.value?.dataModeFallback?.fallbackApplied === true,
  )
  const effectiveMode = computed<EffectiveDataMode | null>(
    () => task.value?.effectiveDataMode ?? result.value?.dataMode?.effectiveDataMode ?? null,
  )

  function clearData(): void {
    task.value = null
    events.value = []
    unknownEvents.value = []
    diagnostics.value = []
    result.value = null
    candidates.value = null
    layersMeta.value = []
    layerPayloads.value = {}
    loadingLayers.value = []
    layerErrors.value = {}
    error.value = null
    actionError.value = null
    loadingResult.value = false
    reconnectAttempt.value = 0
    seenEventIds = new Set<string>()
    lastEventId = null
    finalizeSequence += 1
  }

  function clearReconnectTimer(): void {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  function closeStream(nextState: StreamState): void {
    intentionalClose = true
    clearReconnectTimer()
    if (abortController) {
      abortController.abort()
      abortController = null
    }
    streamState.value = nextState
  }

  /** 401/403 属于终止状态：展示明确错误并关闭流，不进入重连循环。 */
  function stopForAuthFailure(apiError: ApiError, context: string): boolean {
    if (!isAuthFailureCode(apiError.code)) return false
    error.value = `${context}认证失败（${apiError.code}）：${apiError.message}。请检查 API 令牌或重新登录后刷新页面。`
    diagnostics.value.push(error.value)
    closeStream('closed')
    return true
  }

  function stopStream(): void {
    closeStream('idle')
  }

  function resetAll(): void {
    closeStream('idle')
    clearData()
    taskId.value = null
  }

  // ------------------------------------------------------------------ SSE
  function scheduleReconnect(): void {
    if (intentionalClose || !taskId.value) return
    clearReconnectTimer()
    streamState.value = 'reconnecting'
    reconnectAttempt.value += 1
    const delay = Math.min(10_000, 1000 * 2 ** Math.min(reconnectAttempt.value - 1, 3))
    diagnostics.value.push(
      `事件流已断开，第 ${reconnectAttempt.value} 次重连将在约 ${(delay / 1000).toFixed(0)}s 后进行（后台任务不受影响）`,
    )
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      void resyncAndConnect()
    }, delay)
  }

  async function resyncAndConnect(): Promise<void> {
    if (intentionalClose || !taskId.value) return
    const current = taskId.value
    try {
      const fresh = await getTask(current)
      if (taskId.value !== current) return
      task.value = fresh
      if (statusIsTerminal(fresh.status)) {
        streamState.value = 'closed'
        await finalizeFromServer()
        return
      }
      if (fresh.status === 'WAITING_CLARIFICATION') {
        streamState.value = 'paused'
        await finalizeFromServer()
        return
      }
      reconnectAttempt.value = 0
      void connect()
    } catch (err) {
      if (taskId.value !== current) return
      const apiError = toApiError(err)
      if (stopForAuthFailure(apiError, '查询任务状态')) return
      if (apiError.code === 'TASK_NOT_FOUND') {
        error.value = '任务不存在或已过期，请确认任务 ID 或重新发起分析'
        closeStream('closed')
        return
      }
      diagnostics.value.push(`重连前查询任务状态失败：${apiErrorMessage(err)}`)
      if (shouldReconnectTaskStream(apiError.code)) scheduleReconnect()
    }
  }

  function applyDataModeFallback(data: Record<string, any>): void {
    if (!task.value) return
    const fallback: DataModeFallback | null = data.fallbackApplied ? (data as DataModeFallback) : null
    task.value = {
      ...task.value,
      dataModeFallback: fallback,
      effectiveDataMode: (data.effectiveDataMode as EffectiveDataMode) ?? task.value.effectiveDataMode,
    }
  }

  function handleRawEvent(raw: { id: string | null; event: string | null; data: string }): void {
    let envelope: EventEnvelope
    try {
      envelope = JSON.parse(raw.data) as EventEnvelope
    } catch {
      diagnostics.value.push(`收到无法解析的事件数据（id=${raw.id ?? '未知'}），已忽略`)
      return
    }
    if (
      !envelope ||
      typeof envelope !== 'object' ||
      typeof envelope.eventId !== 'string' ||
      typeof envelope.eventType !== 'string' ||
      typeof envelope.taskId !== 'string' ||
      typeof envelope.data !== 'object' ||
      envelope.data === null
    ) {
      diagnostics.value.push('事件缺少契约字段（eventId/taskId/eventType/timestamp/data），已忽略并记录诊断')
      return
    }
    if (envelope.taskId !== taskId.value) {
      diagnostics.value.push(`收到其他任务的事件（${envelope.taskId}），已忽略`)
      return
    }
    if (!registerTaskEvent(seenEventIds, envelope.eventId)) return // 按 eventId 去重（重连后不重复处理）
    lastEventId = raw.id ?? envelope.eventId
    events.value.push(envelope)

    if (!KNOWN_EVENT_TYPE_SET.has(envelope.eventType)) {
      // 未知事件：忽略业务处理，仅记录诊断，不使页面崩溃
      unknownEvents.value.push({ eventId: envelope.eventId, eventType: envelope.eventType, timestamp: envelope.timestamp })
      diagnostics.value.push(`未知事件类型 ${envelope.eventType}（${envelope.eventId}）已忽略业务处理`)
      return
    }

    switch (envelope.eventType) {
      case 'task_started': {
        if (task.value) {
          task.value = {
            ...task.value,
            status: 'RUNNING',
            currentStage: 'PARSING_INTENT',
            error: null,
            clarification: null,
          }
        }
        break
      }
      case 'parameter_resolution_completed': {
        if (task.value && envelope.data.parameters) {
          task.value = { ...task.value, parameters: envelope.data.parameters }
        }
        break
      }
      case 'data_mode_fallback': {
        applyDataModeFallback({ ...envelope.data, fallbackApplied: true })
        break
      }
      case 'data_acquisition_completed': {
        if (task.value) {
          task.value = {
            ...task.value,
            effectiveDataMode: (envelope.data.effectiveDataMode as EffectiveDataMode) ?? task.value.effectiveDataMode,
            dataModeFallback: (envelope.data.fallback as DataModeFallback | null) ?? task.value.dataModeFallback,
          }
        }
        break
      }
      case 'clarification_required': {
        closeStream('paused')
        void finalizeFromServer()
        break
      }
      case 'task_completed':
      case 'task_failed':
      case 'task_cancelled': {
        closeStream('closed')
        if (TERMINAL_EVENT_TYPES.has(envelope.eventType)) void finalizeFromServer()
        break
      }
      default:
        break
    }
  }

  async function connect(): Promise<void> {
    if (!taskId.value) return
    const current = taskId.value
    if (abortController) {
      abortController.abort()
      abortController = null
    }
    clearReconnectTimer()
    intentionalClose = false
    const controller = new AbortController()
    abortController = controller
    streamState.value = reconnectAttempt.value > 0 ? 'reconnecting' : 'connecting'
    const url = `/api/v1/tasks/${encodeURIComponent(current)}/events${
      lastEventId ? `?lastEventId=${encodeURIComponent(lastEventId)}` : ''
    }`
    try {
      const response = await fetch(url, {
        method: 'GET',
        headers: buildTaskStreamHeaders(apiAuthHeaders()),
        cache: 'no-store',
        signal: controller.signal,
      })
      if (!response.ok) {
        let body: any = null
        try {
          body = await response.json()
        } catch {
          body = null
        }
        throw new ApiError(
          body?.code || `HTTP_${response.status}`,
          body?.message || '事件流连接失败',
          body?.details || {},
          body?.requestId || '',
          response.status,
        )
      }
      if (!response.body) throw new Error('浏览器不支持流式响应或响应为空')
      if (taskId.value !== current || controller.signal.aborted) return
      streamState.value = 'open'
      reconnectAttempt.value = 0
      const reader = response.body.getReader()
      const decoder = new TextDecoder('utf-8')
      let buffer = ''
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const parsed = parseSseBuffer(buffer)
        buffer = parsed.rest
        for (const raw of parsed.events) {
          if (taskId.value !== current) return
          handleRawEvent(raw)
          if (intentionalClose) break
        }
        if (intentionalClose) {
          try {
            await reader.cancel()
          } catch {
            /* 已关闭 */
          }
          break
        }
      }
      if (!intentionalClose && taskId.value === current) {
        // 服务端关闭了流但本地未收到终态/澄清事件：重连前先查询权威任务状态
        reconnectAttempt.value += 1
        scheduleReconnect()
      }
    } catch (err) {
      if (controller.signal.aborted || intentionalClose || taskId.value !== current) return
      const apiError = toApiError(err)
      if (stopForAuthFailure(apiError, '连接任务事件流')) return
      if (apiError.code === 'TASK_NOT_FOUND') {
        error.value = '任务不存在或已过期，请确认任务 ID 或重新发起分析'
        closeStream('closed')
        return
      }
      diagnostics.value.push(`事件流连接失败：${apiError.message}`)
      if (shouldReconnectTaskStream(apiError.code)) scheduleReconnect()
    } finally {
      if (abortController === controller) abortController = null
    }
  }

  // ------------------------------------------------------------ task loading
  async function attach(id: string): Promise<void> {
    closeStream('idle')
    clearData()
    taskId.value = id
    loading.value = true
    try {
      await finalizeFromServer(false)
      if (taskId.value !== id) return
      if (task.value && !statusIsTerminal(task.value.status) && task.value.status !== 'WAITING_CLARIFICATION') {
        intentionalClose = false
        void connect()
      }
    } finally {
      loading.value = false
    }
  }

  async function refreshTask(): Promise<void> {
    if (!taskId.value) return
    const current = taskId.value
    try {
      const fresh = await getTask(current)
      if (taskId.value === current) task.value = fresh
    } catch (err) {
      handleLoadError(err)
    }
  }

  function handleLoadError(err: unknown): void {
    const apiError = toApiError(err)
    if (stopForAuthFailure(apiError, '加载任务结果')) return
    if (apiError.code === 'TASK_NOT_FOUND') {
      error.value = '任务不存在或已过期，请确认任务 ID 或重新发起分析'
      closeStream('closed')
      return
    }
    diagnostics.value.push(`查询任务失败：${apiErrorMessage(err)}`)
  }

  /**
   * 以服务端任务状态为准刷新任务；若已完成，拉取 result/candidates/layers 元数据。
   * 图层几何数据由地图按可见性调用 ensureLayer 懒加载。
   */
  async function finalizeFromServer(setLoading = true): Promise<void> {
    const current = taskId.value
    if (!current) return
    const seq = ++finalizeSequence
    if (setLoading) loadingResult.value = true
    try {
      const fresh = await getTask(current)
      if (seq !== finalizeSequence || taskId.value !== current) return
      task.value = fresh
      error.value = null
      if (fresh.status === 'COMPLETED') {
        const [resultData, candidateData, layerList] = await Promise.all([
          getResult(current),
          getCandidates(current),
          getLayers(current),
        ])
        if (seq !== finalizeSequence || taskId.value !== current) return
        result.value = resultData as unknown as AnalysisResult
        candidates.value = candidateData
        layersMeta.value = layerList.items
        layerPayloads.value = {}
        layerErrors.value = {}
        loadingLayers.value = []
      }
    } catch (err) {
      if (seq !== finalizeSequence || taskId.value !== current) return
      const apiError = toApiError(err)
      if (stopForAuthFailure(apiError, '加载任务结果')) return
      if (apiError.code === 'RESULT_NOT_READY' || apiError.code === 'TASK_NOT_FOUND') {
        handleLoadError(err)
      } else if (apiError.code === 'NETWORK_ERROR') {
        diagnostics.value.push(`结果加载失败（网络）：${apiErrorMessage(err)}`)
      } else {
        error.value = `结果加载失败：${apiErrorMessage(err)}`
      }
    } finally {
      if (seq === finalizeSequence) loadingResult.value = false
    }
  }

  async function reloadTask(): Promise<void> {
    if (!taskId.value) return
    error.value = null
    closeStream('idle')
    await finalizeFromServer(true)
    if (taskId.value && task.value && !statusIsTerminal(task.value.status) && task.value.status !== 'WAITING_CLARIFICATION') {
      intentionalClose = false
      reconnectAttempt.value = 0
      void connect()
    }
  }

  // --------------------------------------------------------------- actions
  async function submitClarification(answers: Record<string, any>): Promise<boolean> {
    if (!taskId.value) return false
    actionError.value = null
    const current = taskId.value
    try {
      const updated = await apiSubmitClarification(current, answers)
      if (taskId.value !== current) return false
      task.value = updated
      error.value = null
      reconnectAttempt.value = 0
      intentionalClose = false
      void connect()
      return true
    } catch (err) {
      actionError.value = apiErrorMessage(err)
      return false
    }
  }

  async function cancel(): Promise<boolean> {
    if (!taskId.value) return false
    actionError.value = null
    const current = taskId.value
    try {
      await apiCancelTask(current)
      if (taskId.value === current) await refreshTask()
      return true
    } catch (err) {
      actionError.value = apiErrorMessage(err)
      return false
    }
  }

  async function ensureLayer(layerId: string): Promise<void> {
    if (!taskId.value) return
    if (layerPayloads.value[layerId] || loadingLayers.value.includes(layerId)) return
    const meta = layersMeta.value.find((item) => item.layerId === layerId)
    if (!meta) return
    const current = taskId.value
    loadingLayers.value = [...loadingLayers.value, layerId]
    try {
      const payload = await getLayerByUrl(meta.url)
      if (taskId.value !== current) return
      layerPayloads.value = { ...layerPayloads.value, [layerId]: payload }
    } catch (err) {
      layerErrors.value = { ...layerErrors.value, [layerId]: apiErrorMessage(err) }
    } finally {
      loadingLayers.value = loadingLayers.value.filter((id) => id !== layerId)
    }
  }

  function isLayerLoading(layerId: string): boolean {
    return loadingLayers.value.includes(layerId)
  }

  return {
    taskId,
    task,
    events,
    unknownEvents,
    diagnostics,
    streamState,
    reconnectAttempt,
    error,
    actionError,
    loading,
    loadingResult,
    result,
    candidates,
    layersMeta,
    layerPayloads,
    loadingLayers,
    layerErrors,
    isTerminal,
    isActive,
    waitingClarification,
    isMock,
    effectiveMode,
    attach,
    resetAll,
    refreshTask,
    finalizeFromServer,
    reloadTask,
    submitClarification,
    cancel,
    ensureLayer,
    isLayerLoading,
    stopStream,
  }
})
