import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { parseAgentMessage } from '@/api/agent'
import type { AgentParameterCatalogItem, AgentParseResponse, AgentRegionError, AgentRegionIntent } from '@/api/agent'
import { apiErrorMessage } from '@/api/http'
import { createAnalysis } from '@/api/tasks'
import type {
  ClarificationField,
  CreateAnalysisPayload,
  DataMode,
  ParameterValue,
  RegionRecord,
} from '@/api/types'

import { useChatStore } from './chat'
import { useMapStore } from './map'
import { useRegionStore } from './region'
import { useTaskStore } from './task'

export type SettingsFocus = 'region' | 'count' | 'radius' | 'mode'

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
const PARAM_LABELS: Record<string, string> = {
  newFacilityCount: '推荐新增药店数量',
  serviceThresholdMeters: '药店服务半径',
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
  return envMode === 'MOCK' || envMode === 'AUTO' ? envMode : 'REAL'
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
  const mapStore = useMapStore()
  const regionStore = useRegionStore()
  const taskStore = useTaskStore()

  const sessionId = ref(loadSessionId())
  const dataMode = ref<DataMode>(defaultDataMode())
  const draft = ref<AgentDraft | null>(null)
  const parsing = ref(false)
  const starting = ref(false)
  const error = ref<string | null>(null)
  const actionError = ref<string | null>(null)
  const settingsOpen = ref(false)
  const settingsFocus = ref<SettingsFocus | null>(null)
  const settingsRequest = ref(0)
  const draftVersion = ref(0)

  const clarifications = computed<ClarificationField[]>(() => draft.value?.clarifications ?? [])
  const needsClarification = computed(() => clarifications.value.length > 0)
  const needsRegion = computed(() => Boolean(draft.value) && !draft.value?.regionResolved)
  const canConfirm = computed(() => {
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

  function applyResponse(resp: AgentParseResponse, lastPrompt: string): void {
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
      startedTaskId: null,
      updatedAt: resp.updatedAt,
    }
    if (resp.sessionId) {
      sessionId.value = resp.sessionId
      rememberSessionId(resp.sessionId)
    }
    draftVersion.value += 1
    actionError.value = null
  }

  async function parsePrompt(
    text: string,
    options: { silentUser?: boolean; keepLastPrompt?: boolean; currentRegionId?: string | null } = {},
  ): Promise<boolean> {
    const trimmed = text.trim()
    if (!trimmed || parsing.value) return false
    if (!options.silentUser) chat.addUser(trimmed)
    parsing.value = true
    error.value = null
    actionError.value = null
    try {
      const context = buildContext()
      const payload = {
        sessionId: sessionId.value,
        userPrompt: trimmed,
        currentRegionId: options.currentRegionId ?? regionStore.current?.regionId ?? null,
        ...(context ? { context } : {}),
      }
      const resp = await parseAgentMessage(payload)
      if (!resp.supported) {
        chat.addAssistant(resp.reply || '当前版本仅支持药店（PHARMACY）场景。', 'error')
        return false
      }
      const lastPrompt = options.keepLastPrompt
        ? (draft.value?.lastPrompt || '分析当前区域药店覆盖情况')
        : trimmed
      applyResponse(resp, lastPrompt)
      if (resp.reply) {
        chat.addAssistant(resp.reply, resp.needsClarification ? 'clarification' : resp.needsRegion ? 'info' : 'region')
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
    }
  }

  /** 精确设置或地图绘制更新了 regionStore.current 后，把新区域同步进对话草稿 */
  async function syncCurrentRegion(region: RegionRecord): Promise<void> {
    if (parsing.value) return
    if (draft.value?.regionId === region.regionId && draft.value.regionResolved?.regionId === region.regionId) return
    await parsePrompt('使用当前选中的区域', { silentUser: true, keepLastPrompt: true, currentRegionId: region.regionId })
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
    draftVersion.value += 1
    if (!options.silent) {
      chat.addSystem(
        `参数已更新：${PARAM_LABELS[name] ?? name} = ${fmtParam(spec, normalized)}（用户显式输入，优先级最高；待你确认后才会开始分析）。`,
        'info',
      )
    }
    return true
  }

  function answerClarifications(answers: Record<string, unknown>): boolean {
    let allOk = true
    for (const [name, value] of Object.entries(answers)) {
      if (!setParameter(name, value, { silent: true })) allOk = false
    }
    if (!allOk) return false
    const current = draft.value
    if (!current) return false
    if (current.clarifications.length === 0 && canConfirm.value) {
      const bits: string[] = []
      for (const spec of current.parameterCatalog) {
        const param = current.parameters[spec.name]
        if (param?.effectiveValue !== null && param?.effectiveValue !== undefined) {
          bits.push(`${PARAM_LABELS[spec.name] ?? spec.name} ${fmtParam(spec, param.effectiveValue)}`)
        }
      }
      chat.addAssistant(`参数已补充完整：${bits.join('、')}。点击「开始分析」或回复“开始分析”即可执行。`, 'info')
    } else if (current.clarifications.length > 0) {
      chat.addAssistant(`还有参数需要补充：${current.clarifications.map((field) => field.question).join('；')}`, 'clarification')
    }
    return true
  }

  async function startAnalysis(): Promise<string | null> {
    const current = draft.value
    const region = current?.regionResolved
    if (!current || !region || !canConfirm.value) return null
    if (starting.value) return null
    if (taskStore.isActive) {
      error.value = '当前任务仍在执行，请等待完成或取消后再开始新的分析'
      return null
    }
    starting.value = true
    error.value = null
    actionError.value = null
    try {
      const analysisConfig: NonNullable<CreateAnalysisPayload['analysisConfig']> = {}
      const parsedParameters: Record<string, unknown> = {}
      for (const [name, param] of Object.entries(current.parameters)) {
        if (param.validationStatus !== 'VALID' || param.effectiveValue === null || param.effectiveValue === undefined) continue
        if (param.source === 'USER_EXPLICIT') {
          analysisConfig[name] = { value: param.effectiveValue, source: 'USER_EXPLICIT', userConfirmed: true }
        } else if (param.source === 'LLM_PARSED') {
          parsedParameters[name] = param.effectiveValue
        }
        // APPLICATION_DEFAULT 不随请求发送，由后端按当前行业配置重新填默认值
      }
      const payload: CreateAnalysisPayload = {
        sessionId: sessionId.value,
        region: { regionId: region.regionId },
        applicationType: 'PHARMACY',
        userPrompt: current.lastPrompt || '分析当前区域药店覆盖情况',
        dataMode: dataMode.value,
      }
      if (Object.keys(analysisConfig).length > 0) payload.analysisConfig = analysisConfig
      if (Object.keys(parsedParameters).length > 0) payload.parsedParameters = parsedParameters
      const created = await createAnalysis(payload)
      current.startedTaskId = created.taskId
      draft.value = { ...current }
      draftVersion.value += 1
      chat.addSystem(`分析任务已确认并进入后台队列：${created.taskId} · 请求数据模式 ${created.requestedDataMode}`, 'info')
      return created.taskId
    } catch (err) {
      error.value = apiErrorMessage(err)
      chat.addError(`创建分析任务失败：${error.value}`)
      return null
    } finally {
      starting.value = false
    }
  }

  function openSettings(focus: SettingsFocus | null = null): void {
    settingsOpen.value = true
    settingsFocus.value = focus
    settingsRequest.value += 1
    actionError.value = null
  }

  function toggleSettings(): void {
    settingsOpen.value = !settingsOpen.value
    if (settingsOpen.value) {
      settingsFocus.value = null
      settingsRequest.value += 1
    }
  }

  function closeSettings(): void {
    settingsOpen.value = false
  }

  function clearActionError(): void {
    actionError.value = null
  }

  return {
    sessionId,
    dataMode,
    draft,
    parsing,
    starting,
    error,
    actionError,
    settingsOpen,
    settingsFocus,
    settingsRequest,
    draftVersion,
    clarifications,
    needsClarification,
    needsRegion,
    canConfirm,
    parsePrompt,
    syncCurrentRegion,
    setParameter,
    answerClarifications,
    startAnalysis,
    openSettings,
    toggleSettings,
    closeSettings,
    clearActionError,
    buildContext,
  }
})
