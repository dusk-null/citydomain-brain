import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { chatWithAgentStream, getAgentSessionHistory } from '@/api/agent'
import type {
  AgentChatPayload,
  AgentChatResponse,
  AgentParameterCatalogItem,
  AgentRegionError,
  AgentRegionIntent,
  AgentTaskCreated,
  AgentUiEvent,
} from '@/api/agent'
import { apiErrorMessage } from '@/api/http'
import type { ClarificationField, DataMode, ParameterValue, RegionRecord } from '@/api/types'
import { isUserLocationPrompt } from '@/utils/geolocation'
import type { BrowserLocation } from '@/utils/geolocation'
import { buildParameterUpdateMessage, isConfirmationFailureCode } from '@/utils/agentInteraction'
import { isLocationReassignmentPrompt, requiresRealBrowserGps } from '@/utils/locationContext'
import type { SelectedLocationContext } from '@/utils/locationContext'

import { useChatStore } from './chat'
import { useGeolocationStore } from './geolocation'
import { useMapStore } from './map'
import { useRegionStore } from './region'
import { useTaskStore } from './task'

export interface AgentDraft {
  regionId: string | null
  regionResolved: RegionRecord | null
  regionIntent: AgentRegionIntent | null
  regionError: AgentRegionError | null
  parameters: Record<string, ParameterValue>
  parameterCatalog: AgentParameterCatalogItem[]
  clarifications: ClarificationField[]
  lastPrompt: string
  startedTaskId: string | null
  updatedAt?: string
}

const SESSION_STORAGE_KEY = 'cdb_agent_session_v1'
const USER_MEMORY_KEY = 'cdb_agent_user_memory_v1'

function memoryUserId(): string {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return 'anonymous-browser'
    let value = window.localStorage.getItem(USER_MEMORY_KEY)
    if (!value) {
      value = `anon_${globalThis.crypto?.randomUUID?.() ?? Math.random().toString(36).slice(2)}`
      window.localStorage.setItem(USER_MEMORY_KEY, value)
    }
    return value
  } catch {
    return 'anonymous-browser'
  }
}
const PARAM_LABELS: Record<string, string> = {
  newFacilityCount: '优化预算（新增药店数量）',
  serviceThresholdMeters: '药店服务半径',
}
const STREAM_NODE_LABELS: Record<string, string> = {
  start: '正在连接 Agent…',
  parse_intent: '正在理解你的需求…',
  extract_parameters: '正在抽取分析参数…',
  resolve_region_intent: '正在解析并定位区域…',
  resolve_parameters: '正在合并参数与来源…',
  validate_parameters: '正在校验参数规格…',
  check_clarification: '正在检查是否可确认…',
  plan_capabilities: '正在规划白名单能力…',
  execute_tools: '正在创建分析任务…',
}

function createSessionId(): string {
  return `session_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 9)}`
}

function loadSessionId(): string {
  try {
    const existing = window.sessionStorage.getItem(SESSION_STORAGE_KEY)
    if (existing) return existing
    const id = createSessionId()
    window.sessionStorage.setItem(SESSION_STORAGE_KEY, id)
    return id
  } catch {
    return createSessionId()
  }
}

function rememberSessionId(id: string): void {
  try {
    window.sessionStorage.setItem(SESSION_STORAGE_KEY, id)
  } catch {
    /* sessionStorage 不可用不影响对话 */
  }
}

function defaultDataMode(): DataMode {
  const envMode = import.meta.env.VITE_DEFAULT_DATA_MODE
  return envMode === 'MOCK' ? 'MOCK' : 'REAL'
}

function normalizeParameters(raw: Record<string, ParameterValue> | undefined): Record<string, ParameterValue> {
  const normalized: Record<string, ParameterValue> = {}
  for (const [name, item] of Object.entries(raw ?? {})) {
    normalized[name] = {
      value: item.value ?? null,
      source: item.source,
      userConfirmed: Boolean(item.userConfirmed),
      validationStatus: item.validationStatus ?? 'PENDING',
      effectiveValue: item.effectiveValue ?? null,
      validationMessage: item.validationMessage ?? null,
    }
  }
  return normalized
}

function fmtParam(spec: AgentParameterCatalogItem | undefined, value: unknown): string {
  if (spec?.name === 'serviceThresholdMeters') return `${value} 米`
  if (spec?.name === 'newFacilityCount') return `${value} 家`
  return `${value ?? ''}${spec?.unit ? ` ${spec.unit}` : ''}`
}

export const useAgentStore = defineStore('agent', () => {
  const chat = useChatStore()
  const geolocationStore = useGeolocationStore()
  let promptRequestSequence = 0
  let locationRequestCounter = 0

  function nextLocationRequestId(): number {
    const persisted = geolocationStore.selectedLocation?.requestId ?? 0
    locationRequestCounter = Math.max(Date.now(), persisted + 1, locationRequestCounter + 1)
    return locationRequestCounter
  }
  const mapStore = useMapStore()
  const regionStore = useRegionStore()
  const taskStore = useTaskStore()

  const sessionId = ref(loadSessionId())
  const dataMode = ref<DataMode>(defaultDataMode())
  const draft = ref<AgentDraft | null>(null)
  /** Newly drawn region waiting for the user's explicit confirmation; drawing alone never creates a draft/task. */
  const pendingDrawingRegion = ref<RegionRecord | null>(null)
  const parsing = ref(false)
  const starting = ref(false)
  const error = ref<string | null>(null)
  const actionError = ref<string | null>(null)
  const draftVersion = ref(0)
  /** 最近一轮 /agent/chat 的 uiEvents（区域卡/澄清卡/确认卡/任务卡/错误卡的状态来源） */
  const lastUiEvents = ref<AgentUiEvent[]>([])
  /** 当前已创建的任务摘要：用于对话内 task_card；任务明细/进度由 taskStore + TaskProgress 提供 */
  const latestTask = ref<AgentTaskCreated | null>(null)
  /** 最近一个 /agent/chat/stream `agent_progress` 事件的节点（用于对话内进度文案） */
  const streamNode = ref<string | null>(null)
  /** 阶段 7：最近一轮对话审计（parseSource / LLM 元数据 / 预算 / taskCreated），由响应 turnAudit 提供 */
  const lastTurnAudit = ref<Record<string, any> | null>(null)
  /** 阶段 10：最近一次确认回合的 Registry 工具计划（capabilityPlan；含 toolPlan/delegatedSkills/skippedSkills） */
  const lastCapabilityPlan = ref<Record<string, any> | null>(null)
  /** 服务端签发、绑定待确认草稿的确认凭据；无凭据不能进入确认流程（LLM 无法生成/修改此字段） */
  const confirmationToken = ref<string | null>(null)

  const streamStage = computed(() =>
    streamNode.value ? (STREAM_NODE_LABELS[streamNode.value] ?? `正在执行 ${streamNode.value}…`) : '正在理解你的需求、解析区域并定位地图…',
  )
  const clarifications = computed<ClarificationField[]>(() => draft.value?.clarifications ?? [])
  const needsClarification = computed(() => clarifications.value.length > 0)
  const needsRegion = computed(() => Boolean(draft.value) && !draft.value?.regionResolved)
  const canConfirm = computed(() => {
    // 新的一轮仍在解析草稿时，旧确认卡必须冻结，不能用旧快照确认。
    if (parsing.value) return false
    if (pendingDrawingRegion.value) return false
    if (!confirmationToken.value) return false
    const current = draft.value
    if (!current || !current.regionResolved) return false
    if (current.clarifications.length > 0) return false
    for (const spec of current.parameterCatalog) {
      if (!spec.required) continue
      const param = current.parameters[spec.name]
      if (!param || param.validationStatus !== 'VALID' || param.effectiveValue === null || param.effectiveValue === undefined) {
        return false
      }
    }
    return Object.values(current.parameters).every(
      (param) =>
        param.validationStatus === 'VALID' && param.effectiveValue !== null && param.effectiveValue !== undefined,
    )
  })

  function specFor(name: string): AgentParameterCatalogItem | undefined {
    return draft.value?.parameterCatalog.find((item) => item.name === name)
  }

  function buildContext(): {
    regionId: string | null
    parameters: Record<string, { value: unknown; source?: string }>
    clarificationFields: string[]
  } | null {
    const current = draft.value
    if (!current) return null
    const parameters: Record<string, { value: unknown; source?: string }> = {}
    for (const [name, param] of Object.entries(current.parameters)) {
      if (param.source === 'APPLICATION_DEFAULT') continue
      const raw = param.validationStatus === 'VALID' ? param.effectiveValue : param.value
      if (raw === null || raw === undefined) continue
      parameters[name] = { value: raw, source: param.source }
    }
    return {
      regionId: current.regionId,
      parameters,
      clarificationFields: current.clarifications.map((field) => field.parameterName),
    }
  }

  function applyResponse(
    resp: AgentChatResponse,
    lastPrompt: string,
    options: { preserveStarted?: boolean } = {},
  ): void {
    const previousCatalog = draft.value?.parameterCatalog ?? []
    draft.value = {
      regionId: resp.regionResolved?.regionId ?? resp.draft?.regionId ?? null,
      regionResolved: resp.regionResolved ?? null,
      regionIntent: resp.regionIntent ?? resp.draft?.regionIntent ?? null,
      regionError: resp.regionError ?? null,
      parameters: normalizeParameters(resp.parameters),
      parameterCatalog: resp.parameterCatalog ?? previousCatalog,
      clarifications: resp.clarifications ?? [],
      lastPrompt,
      startedTaskId: options.preserveStarted ? (draft.value?.startedTaskId ?? null) : null,
      updatedAt: resp.updatedAt,
    }
    lastUiEvents.value = resp.uiEvents ?? []
    lastTurnAudit.value = resp.turnAudit ?? null
    lastCapabilityPlan.value = resp.capabilityPlan && Object.keys(resp.capabilityPlan).length ? resp.capabilityPlan : null
    confirmationToken.value = resp.canConfirm && resp.confirmationToken ? resp.confirmationToken : null
    if (!options.preserveStarted) latestTask.value = null
    if (resp.sessionId) {
      sessionId.value = resp.sessionId
      rememberSessionId(resp.sessionId)
    }
    draftVersion.value += 1
    actionError.value = null
  }

  async function parsePrompt(
    text: string,
    options: { silentUser?: boolean; keepLastPrompt?: boolean; currentRegionId?: string | null; preservePendingDrawing?: boolean } = {},
  ): Promise<boolean> {
    const trimmed = text.trim()
    if (!trimmed || parsing.value || starting.value) return false
    if (!options.preservePendingDrawing) pendingDrawingRegion.value = null
    const requestSequence = ++promptRequestSequence
    const locationRequestId = nextLocationRequestId()
    if (!options.silentUser) chat.addUser(trimmed)
    parsing.value = true
    error.value = null
    actionError.value = null
    streamNode.value = null
    try {
      // 统一选定位置上下文：普通“当前位置”优先使用最近一次明确选定位置；
      // 只有“真实当前位置/重新定位我/我现在所在的位置”才强制刷新浏览器 GPS。
      const locationReassignment = isLocationReassignmentPrompt(trimmed)
      const asksCurrentLocation = isUserLocationPrompt(trimmed) && !locationReassignment
      const forcesRealGps = requiresRealBrowserGps(trimmed)
      let userLocation: BrowserLocation | null = null
      let locationContext: SelectedLocationContext | null = geolocationStore.selectedLocation
      let requireBrowserGps = false
      if (forcesRealGps) {
        requireBrowserGps = true
        locationContext = null
        const gps = await geolocationStore.ensurePosition()
        if (gps) {
          geolocationStore.selectBrowserGps(gps, { requestId: locationRequestId })
          locationContext = geolocationStore.selectedLocation
          userLocation = gps
        }
      } else if (asksCurrentLocation && !locationContext) {
        const gps = await geolocationStore.ensurePosition()
        if (gps) {
          geolocationStore.selectBrowserGps(gps, { onlyIfNoSelection: true, requestId: locationRequestId })
          locationContext = geolocationStore.selectedLocation
          userLocation = gps
        }
      } else if (asksCurrentLocation && locationContext?.source === 'BROWSER_GPS') {
        // Legacy GPS-only field is still sent for BROWSER_GPS, but no new Geolocation call.
        userLocation = {
          longitude: locationContext.coordinates.longitude,
          latitude: locationContext.coordinates.latitude,
          accuracy: locationContext.accuracy ?? 0,
          source: 'BROWSER_GEOLOCATION',
          timestamp: locationContext.timestamp,
        }
      }
      const context = buildContext()
      const payload: AgentChatPayload = {
        sessionId: sessionId.value,
        userId: memoryUserId(),
        message: trimmed,
        dataMode: dataMode.value,
        currentRegionId: options.currentRegionId ?? regionStore.current?.regionId ?? null,
        ...(userLocation
          ? {
              userLocation: {
                longitude: userLocation.longitude,
                latitude: userLocation.latitude,
                accuracy: userLocation.accuracy,
              },
            }
          : {}),
        ...(locationContext ? { locationContext } : {}),
        ...(requireBrowserGps ? { requireBrowserGps: true } : {}),
        ...(context ? { context } : {}),
      }
      const resp = await chatWithAgentStream(payload, (evt) => {
        if (evt.event === 'agent_progress' && evt.data?.node) streamNode.value = String(evt.data.node)
      })
      // Only the latest user operation may commit draft/region/token/map state.
      // This guard also covers normal analysis turns (previous code guarded MAP_LOCATION only).
      if (requestSequence !== promptRequestSequence) return true
      lastUiEvents.value = resp.uiEvents ?? []
      lastTurnAudit.value = resp.turnAudit ?? null
      if (resp.parseSource === 'DRAFT_CANCELLED') {
        draft.value = null
        confirmationToken.value = null
        latestTask.value = null
        error.value = null
        actionError.value = null
        draftVersion.value += 1
        regionStore.clear()
        mapStore.requestFit()
        if (resp.reply) chat.addAssistant(resp.reply, 'info')
        return true
      }
      if (resp.parseSource === 'MAP_LOCATION') {
        // Pure map operation: keep the analysis draft/region/confirmation state untouched.
        // A slower older response must never overwrite a newer prompt's map focus.
        const mapEvent = resp.uiEvents?.find((event) => event.type === 'map_fly_to' || event.data?.operation === 'MAP_FLY_TO')
        if (mapEvent?.data) {
          const longitude = Number(mapEvent.data.longitude)
          const latitude = Number(mapEvent.data.latitude)
          if (Number.isFinite(longitude) && Number.isFinite(latitude)) {
            mapStore.flyToLocation({
              locationName: String(mapEvent.data.locationName || '地点'),
              formattedAddress: mapEvent.data.formattedAddress ? String(mapEvent.data.formattedAddress) : undefined,
              longitude,
              latitude,
              zoom: Number(mapEvent.data.zoom) || 16,
              provider: mapEvent.data.provider ? String(mapEvent.data.provider) : undefined,
              dataSource: mapEvent.data.dataSource ? String(mapEvent.data.dataSource) : undefined,
              coordinateSystem: mapEvent.data.coordinateSystem ? String(mapEvent.data.coordinateSystem) : undefined,
            })
            geolocationStore.updateSelectedFromMapData(mapEvent.data, locationRequestId)
          }
        }
        if (resp.reply) chat.addAssistant(resp.reply, 'info')
        return true
      }
      if (
        resp.parseSource === 'SMALL_TALK' ||
        resp.parseSource === 'MAP_LOCATION_GUIDANCE' ||
        resp.parseSource === 'LLM_CHAT' ||
        resp.parseSource === 'LLM_AGENT'
      ) {
        // 寒暄：后端快速友好回复，不改动当前会话草稿/区域/参数，也不创建任务
        chat.addAssistant(resp.reply, 'info')
        return true
      }
      if (!resp.supported) {
        chat.addAssistant(resp.reply || '当前版本仅支持药店（PHARMACY）场景。', 'error')
        return false
      }
      const lastPrompt = options.keepLastPrompt
        ? (draft.value?.lastPrompt || '分析当前区域药店覆盖情况')
        : trimmed
      applyResponse(resp, lastPrompt)
      if (resp.taskCreated) {
        // 阶段 17：未指定新增数量时后端按自动评估 k 直接开始分析（无需手动确认），这里接纳 taskCreated 并标记任务
        latestTask.value = resp.taskCreated
        if (draft.value) {
          draft.value.startedTaskId = resp.taskCreated.taskId
          draftVersion.value += 1
        }
      }
      if (resp.reply) {
        chat.addAssistant(
          resp.reply,
          resp.taskCreated ? 'result' : resp.needsClarification ? 'clarification' : resp.needsRegion ? 'info' : 'region',
        )
      }
      if (resp.regionResolved) {
        regionStore.setCurrent(resp.regionResolved)
        mapStore.requestFit()
      } else if (resp.needsRegion && regionStore.current) {
        // 用户明确表达了新区域但后端未能解析（或没有可用区域）时清空旧区域，避免发生“以为换了区域”的误确认
        regionStore.clear()
      }
      return true
    } catch (err) {
      error.value = apiErrorMessage(err)
      chat.addError(`需求解析失败：${error.value}`)
      return false
    } finally {
      parsing.value = false
      streamNode.value = null
    }
  }

  /** 地图绘制更新了 regionStore.current 后，把新区域同步进对话草稿 */
  function setPendingDrawingRegion(region: RegionRecord): void {
    if (region.regionType !== 'USER_DRAWING') return
    if (draft.value?.regionId === region.regionId && draft.value.regionResolved?.regionId === region.regionId) return
    pendingDrawingRegion.value = region
    // An old draft's confirmation token must never authorize the new drawing.
    confirmationToken.value = null
    draftVersion.value += 1
    error.value = null
    actionError.value = null
  }

  /** Explicit confirmation of a drawn region: prepare the draft, then start analysis. */
  async function confirmPendingDrawing(): Promise<string | null> {
    const region = pendingDrawingRegion.value
    if (!region || parsing.value || starting.value) return null
    await parsePrompt('使用当前选中的区域', {
      silentUser: true,
      keepLastPrompt: true,
      currentRegionId: region.regionId,
      preservePendingDrawing: true,
    })
    if (pendingDrawingRegion.value?.regionId === region.regionId) pendingDrawingRegion.value = null
    if (!canConfirm.value || !draft.value?.regionResolved || draft.value.regionId !== region.regionId) return null
    return startAnalysis()
  }

  /** 地图绘制更新了 regionStore.current 后，把新区域同步进对话草稿（非绘制区域解析用） */
  async function syncCurrentRegion(region: RegionRecord): Promise<void> {
    if (parsing.value || starting.value) return
    if (draft.value?.regionId === region.regionId && draft.value.regionResolved?.regionId === region.regionId) return
    await parsePrompt('使用当前选中的区域', { silentUser: true, keepLastPrompt: true, currentRegionId: region.regionId })
  }

  /** 地图右键取消选中：清空当前草稿的区域与本轮上下文（不改 sessionId / 历史消息） */
  function clearRegionSelection(): void {
    if (starting.value) return
    pendingDrawingRegion.value = null
    if (!draft.value?.regionResolved && !draft.value?.regionId) return
    draft.value = null
    confirmationToken.value = null
    latestTask.value = null
    actionError.value = null
    draftVersion.value += 1
  }

  function setParameter(name: string, rawValue: unknown, options: { silent?: boolean } = {}): boolean {
    const current = draft.value
    if (!current) return false
    const spec = specFor(name)
    if (!spec) {
      actionError.value = `未知参数：${name}`
      return false
    }
    if (rawValue === '' || rawValue === null || rawValue === undefined) {
      actionError.value = `${PARAM_LABELS[name] ?? name}不能为空`
      return false
    }
    const numeric = Number(rawValue)
    if (!Number.isFinite(numeric)) {
      actionError.value = `${PARAM_LABELS[name] ?? name}必须是数字`
      return false
    }
    if (spec.type === 'int' && !Number.isInteger(numeric)) {
      actionError.value = `${PARAM_LABELS[name] ?? name}必须是整数`
      return false
    }
    if (spec.minimum !== undefined && spec.minimum !== null && numeric < spec.minimum) {
      actionError.value = `${PARAM_LABELS[name] ?? name}不能小于 ${spec.minimum}${spec.unit ? ` ${spec.unit}` : ''}`
      return false
    }
    if (spec.maximum !== undefined && spec.maximum !== null && numeric > spec.maximum) {
      actionError.value = `${PARAM_LABELS[name] ?? name}不能大于 ${spec.maximum}${spec.unit ? ` ${spec.unit}` : ''}`
      return false
    }
    actionError.value = null
    const normalized = spec.type === 'int' ? Math.trunc(numeric) : numeric
    const previous = current.parameters[name]
    if (
      previous &&
      previous.source === 'USER_EXPLICIT' &&
      previous.validationStatus === 'VALID' &&
      previous.effectiveValue === normalized
    ) {
      return true
    }
    draft.value = {
      ...current,
      startedTaskId: null,
      parameters: {
        ...current.parameters,
        [name]: {
          value: normalized,
          source: 'USER_EXPLICIT',
          userConfirmed: true,
          validationStatus: 'VALID',
          effectiveValue: normalized,
          validationMessage: null,
        },
      },
      clarifications: current.clarifications.filter((field) => field.parameterName !== name),
    }
    // Any local-only parameter edit invalidates the server-issued token. It must be
    // re-previewed through the backend before a new token can authorize a task.
    confirmationToken.value = null
    draftVersion.value += 1
    latestTask.value = null
    if (!options.silent) {
      chat.addSystem(
        `参数已更新：${PARAM_LABELS[name] ?? name} = ${fmtParam(spec, normalized)}（用户显式输入，优先级最高；待你确认后才会开始分析）。`,
        'info',
      )
    }
    return true
  }

  async function answerClarifications(answers: Record<string, unknown>): Promise<boolean> {
    if (!draft.value || parsing.value) return false
    const clauses = buildParameterUpdateMessage(answers, PARAM_LABELS)
    if (clauses.length === 0) return false
    // Local state is not authoritative: round-trip through the existing Agent chat/Graph
    // so the server validates values, consumes the updated draft and issues a fresh token.
    return parsePrompt(clauses.join('，'), { silentUser: true, keepLastPrompt: true })
  }

  /**
   * 用户确认后调用 /agent/chat（confirm:true）：
   * - 不在前端拼 /analyses 请求，也不在前端拼 analysisConfig/parsedParameters；发送的是用户当前草稿 context
   * - 后端 Planner 只经白名单 task.create_analysis Skill 调 TaskService.create_task
   * - 只有返回 taskCreated 才视为成功；澄清/错误响应不改 startedTaskId、不伪造任务
   */
  async function startAnalysis(): Promise<string | null> {
    const current = draft.value
    const region = current?.regionResolved
    if (!current || !region || !canConfirm.value) return null
    if (starting.value) return null
    if (parsing.value) return null
    if (taskStore.isActive) {
      error.value = '当前任务仍在执行，请等待完成或取消后再开始新的分析'
      return null
    }
    starting.value = true
    error.value = null
    actionError.value = null
    streamNode.value = null
    const previousLastPrompt = current.lastPrompt || '分析当前区域药店覆盖情况'
    const requestSequence = ++promptRequestSequence
    try {
      const context = buildContext()
      const resp = await chatWithAgentStream(
        {
          sessionId: sessionId.value,
          userId: memoryUserId(),
          confirm: true,
          ...(confirmationToken.value ? { confirmationToken: confirmationToken.value } : {}),
          dataMode: dataMode.value,
          ...(context ? { context } : {}),
        },
        (evt) => {
          if (evt.event === 'agent_progress' && evt.data?.node) streamNode.value = String(evt.data.node)
        },
      )
      if (requestSequence !== promptRequestSequence) return null
      lastUiEvents.value = resp.uiEvents ?? []
      if (resp.supported && resp.taskCreated) {
        applyResponse(resp, previousLastPrompt, { preserveStarted: true })
        latestTask.value = resp.taskCreated
        if (draft.value) {
          draft.value.startedTaskId = resp.taskCreated.taskId
          draftVersion.value += 1
        }
        if (resp.reply) chat.addAssistant(resp.reply, 'result')
        return resp.taskCreated.taskId
      }
      // 确认未成功：可能是后端重新校验后又要求澄清/区域，或 task.create_analysis 失败
      if (resp.supported) applyResponse(resp, previousLastPrompt)
      const kind = resp.needsClarification ? 'clarification' : 'error'
      if (resp.reply) chat.addAssistant(resp.reply || '创建分析任务失败', kind)
      if (!resp.needsClarification) error.value = resp.reply || '创建分析任务失败'
      return null
    } catch (err) {
      error.value = apiErrorMessage(err)
      if (isConfirmationFailureCode((err as any)?.code)) {
        // Rejected/expired/stale preview is not confirmable anymore; force a fresh backend conversation.
        confirmationToken.value = null
        draftVersion.value += 1
      }
      chat.addError(`创建分析任务失败：${error.value}`)
      return null
    } finally {
      starting.value = false
      streamNode.value = null
    }
  }

  function clearActionError(): void {
    actionError.value = null
  }

  /** 工作台刷新恢复：回填最近对话消息与最近一回合审计（含 L4 计划/重规划卡）。 */
  async function restoreSessionHistory(): Promise<void> {
    const sid = sessionId.value
    if (!sid || typeof window === 'undefined') return
    if (promptRequestSequence > 0 || parsing.value || starting.value) return
    try {
      const history = await getAgentSessionHistory(sid)
      // 恢复期间若已开始新的对话/解析，不能用旧历史覆盖当前会话状态。
      if (promptRequestSequence > 0 || parsing.value || starting.value) return
      if (history.messages.length) {
        chat.restore(history.messages)
        lastTurnAudit.value = history.latestTurnAudit ?? null
      }
    } catch {
      // 历史恢复失败不影响正常对话：保留欢迎消息与空审计。
    }
  }

  return {
    sessionId,
    dataMode,
    draft,
    pendingDrawingRegion,
    parsing,
    starting,
    error,
    actionError,
    draftVersion,
    lastUiEvents,
    latestTask,
    streamNode,
    streamStage,
    lastTurnAudit,
    lastCapabilityPlan,
    confirmationToken,
    clarifications,
    needsClarification,
    needsRegion,
    canConfirm,
    parsePrompt,
    restoreSessionHistory,
    syncCurrentRegion,
    setPendingDrawingRegion,
    confirmPendingDrawing,
    clearRegionSelection,
    setParameter,
    answerClarifications,
    startAnalysis,
    clearActionError,
    buildContext,
  }
})
