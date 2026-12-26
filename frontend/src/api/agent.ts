import { parseSseBuffer } from '@/utils/sse'
import type { SelectedLocationContext } from '@/utils/locationContext'

import { ApiError, apiAuthHeaders, apiGet, apiPost } from './http'
import type { ClarificationField, DataMode, ParameterSource, ParameterValue, RegionRecord } from './types'

export type AgentRegionIntentType = 'ADMINISTRATIVE' | 'ADDRESS_BUFFER' | 'DRAWING_REFERENCE' | 'USER_LOCATION' | 'NONE'

export interface AgentRegionIntent {
  type: AgentRegionIntentType
  name?: string | null
  city?: string | null
  level?: 'DISTRICT' | 'CITY' | 'PROVINCE' | 'UNKNOWN'
  address?: string | null
  radiusMeters?: number | null
  confidence?: number
}

export interface AgentDraftParameter {
  value: unknown
  source?: ParameterSource | string
}

export interface AgentDraftPayload {
  regionId: string | null
  regionIntent?: AgentRegionIntent | null
  parameters: Record<string, AgentDraftParameter>
  updatedAt?: string
}

export interface AgentParseContext {
  regionId?: string | null
  parameters: Record<string, AgentDraftParameter>
  clarificationFields?: string[]
}

export interface AgentParsePayload {
  sessionId?: string
  userPrompt: string
  currentRegionId?: string | null
  context?: AgentParseContext
}

export interface AgentParameterCatalogItem {
  name: string
  type: 'int' | 'float' | 'int_list' | string
  description: string
  required: boolean
  default: unknown
  minimum?: number | null
  maximum?: number | null
  unit?: string | null
}

export interface AgentRegionError {
  code: string
  message: string
}

export interface AgentParseResponse {
  sessionId: string
  supported: boolean
  unsupportedReason?: string | null
  parseSource?: string
  warning?: string | null
  updatedAt?: string
  regionIntent?: AgentRegionIntent | null
  regionResolved?: RegionRecord | null
  regionError?: AgentRegionError | null
  needsRegion?: boolean
  parameters?: Record<string, ParameterValue>
  parameterCatalog?: AgentParameterCatalogItem[]
  clarifications?: ClarificationField[]
  needsClarification?: boolean
  canConfirm?: boolean
  reply?: string
  draft?: AgentDraftPayload | null
}

export function parseAgentMessage(payload: AgentParsePayload): Promise<AgentParseResponse> {
  // 兼容旧接口；当前前端主流程使用 /agent/chat（见 chatWithAgent）
  return apiPost<AgentParseResponse>('/agent/parse', payload)
}

/** 前端统一的消息类型（对话主入口）：与 ChatPanel/卡片组件/assistant 文本气泡一一映射。 */
export type AgentUiMessageType = 'user' | 'agent_text' | 'region_card' | 'clarification_card' | 'task_card' | 'error_card'

export interface AgentUiEvent {
  type: AgentUiMessageType | string
  data: Record<string, any>
}

export interface AgentTaskCreated {
  taskId: string
  status: string
  createdAt: string
  sessionId: string
  requestedDataMode: DataMode
  progress: number | null
}

export interface AgentChatWorkflow {
  graph: string
  nodes: string[]
  parseSource?: string | null
  warnings: string[]
}

export interface AgentSkillCall {
  name: string
  version?: string
  status: 'SUCCESS' | 'FAILED' | string
  attempts?: number
  elapsedMs?: number
  output?: Record<string, any> | null
  error?: { code?: string; message?: string; details?: Record<string, any> } | null
}

export interface AgentChatPayload {
  sessionId?: string
  /** 可选匿名长期记忆键（浏览器本地持久 userId，不含个人信息） */
  userId?: string
  message?: string
  currentRegionId?: string | null
  context?: AgentParseContext
  /** 用户点击「开始分析」确认按钮：true 时可不传 message */
  confirm?: boolean
  /** 服务端签发的待确认凭据（从 AgentChatResponse.confirmationToken 回传）；LLM 工具无法伪造 */
  confirmationToken?: string | null
  dataMode?: DataMode
  /** 浏览器当前位置（WGS84），仅用于“当前位置/我的位置”等区域意图 */
  userLocation?: { longitude: number; latitude: number; accuracy?: number }
  /** 统一当前选定位置上下文（WGS84）；MAP_POI/ADDRESS 不会作为 userLocation 上送 */
  locationContext?: SelectedLocationContext
  /** 本轮明确要求真实浏览器定位；后端不得回退到旧 MAP_POI/ADDRESS */
  requireBrowserGps?: boolean
}

/** L4 显式计划步骤（turnAudit.agentLoop.plan.steps[]）。 */
export interface AgentLoopPlanStep {
  step: number
  tool: string
  purpose: string
  expectedObservation?: string
  status: 'planned' | 'done' | 'failed' | string
  executedAtStep?: number
}

/** L4 重规划记录：失败工具与改用的下一步工具（turnAudit.agentLoop.replans[] / plan.revisions[]）。 */
export interface AgentLoopReplan {
  afterStep?: number
  failedTool?: string
  failedError?: string
  toStep?: number
  toTool?: string
  status?: string
  kind?: string
  reason?: string
  [key: string]: any
}

export interface AgentLoopPlan {
  goal?: string
  steps: AgentLoopPlanStep[]
  fallbackStrategy?: string
  source?: string
  promptVersion?: string
  model?: string | null
  revisions?: AgentLoopReplan[]
  [key: string]: any
}

export interface AgentLoopTrace {
  traceVersion?: string
  steps?: number
  toolCalls?: number
  status?: string | null
  fallbackReason?: string | null
  plan?: AgentLoopPlan | null
  replans?: AgentLoopReplan[]
  replanCount?: number
  [key: string]: any
}

export interface AgentTurnAudit {
  agentLoop?: AgentLoopTrace
  [key: string]: any
}

export interface AgentSessionMessage {
  role: 'user' | 'assistant' | 'system' | string
  content: string
}

/** 工作台刷新恢复：最近对话消息 + 最近一回合审计（含 L4 plan/replans）。 */
export interface AgentSessionHistory {
  sessionId: string
  hasSession: boolean
  messages: AgentSessionMessage[]
  messageCount: number
  totalMessages: number
  truncated: boolean
  latestTurnAudit: AgentTurnAudit | null
  turnCount: number
  lastTaskId: string | null
  updatedAt: string | null
  chatSummary?: string | null
}

export function getAgentSessionHistory(sessionId: string, limit = 20): Promise<AgentSessionHistory> {
  return apiGet<AgentSessionHistory>(
    `/agent/sessions/${encodeURIComponent(sessionId)}/history?limit=${encodeURIComponent(String(limit))}`,
  )
}

export interface AgentChatResponse {
  sessionId: string
  turnId: string
  reply: string
  supported: boolean
  parseSource?: string | null
  warning?: string | null
  warnings?: string[]
  regionIntent?: AgentRegionIntent | null
  regionResolved?: RegionRecord | null
  regionError?: AgentRegionError | null
  needsRegion?: boolean
  parameters?: Record<string, ParameterValue>
  parameterCatalog?: AgentParameterCatalogItem[]
  clarifications?: ClarificationField[]
  needsClarification?: boolean
  canConfirm?: boolean
  /** 服务端签发、绑定待确认草稿的确认凭据；canConfirm=true 时下发 */
  confirmationToken?: string | null
  draft?: AgentDraftPayload | null
  uiEvents?: AgentUiEvent[]
  /** 服务端会话绑定的待补充交互摘要；前端只展示/提示，不回传为可信状态 */
  pendingInteraction?: Record<string, any> | null
  skillCalls?: AgentSkillCall[]
  workflow?: AgentChatWorkflow
  taskCreated?: AgentTaskCreated | null
  plannedSkills?: string[]
  capabilityPlan?: Record<string, any>
  budget?: Record<string, any>
  turnAudit?: AgentTurnAudit | null
  updatedAt?: string
}

/** 同步对话接口（保留兼容；前端主流程使用 /agent/chat/stream）。 */
export function chatWithAgent(payload: AgentChatPayload): Promise<AgentChatResponse> {
  return apiPost<AgentChatResponse>('/agent/chat', payload)
}

/** `/agent/chat/stream` SSE 事件名；后端 `AGENT_CHAT_STREAM_EVENTS` 与契约测试逐项同步（不是任务 SSE 事件）。 */
export const AGENT_CHAT_STREAM_EVENTS = ['agent_progress', 'agent_result', 'agent_error'] as const

export interface AgentChatProgress {
  sessionId?: string | null
  turnId?: string | null
  node: string
  status: string
}

export interface AgentChatStreamEvent {
  event: string
  data: any
}

export type AgentChatStreamHandler = (event: AgentChatStreamEvent) => void

/**
 * 对话流式调用：`POST /agent/chat/stream`（fetch + 既有 parseSseBuffer）。
 * - 逐节点 `agent_progress`（轻量）→ `onEvent` 回调更新“正在解析/定位…”进度；
 * - 最终 `agent_result` 的 data 为完整 AgentChatResponse（与同步 /agent/chat data 相同），作为 Promise resolve 值；
 * - `agent_error` / 不完整流 / HTTP 错误 → 抛出 ApiError，不伪装成功；
 * - 未知事件名不崩溃（透传给 onEvent 兼容未来扩展）。
 */
export async function chatWithAgentStream(
  payload: AgentChatPayload,
  onEvent?: AgentChatStreamHandler,
): Promise<AgentChatResponse> {
  const response = await fetch('/api/v1/agent/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...apiAuthHeaders() },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    let body: any = null
    try {
      body = await response.json()
    } catch {
      /* non-JSON error */
    }
    throw new ApiError(
      body?.code || `HTTP_${response.status}`,
      body?.message || `请求失败（HTTP ${response.status}）`,
      body?.details || {},
      body?.requestId || '',
      response.status,
    )
  }
  if (!response.body) throw new ApiError('STREAM_UNSUPPORTED', '浏览器不支持流式响应或响应为空', {}, '', 0)
  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''
  let finalResponse: AgentChatResponse | null = null
  const handleRaw = (eventName: string, dataText: string): void => {
    let data: any
    try {
      data = JSON.parse(dataText)
    } catch {
      throw new ApiError('STREAM_INVALID_JSON', 'Agent 流式响应不是合法 JSON，已中止', {}, '', 0)
    }
    if (eventName === 'agent_error') {
      throw new ApiError(
        data?.code || 'AGENT_EXECUTION_FAILED',
        data?.message || 'Agent 对话流执行失败',
        data?.details || {},
        '',
        0,
      )
    }
    if (eventName === 'agent_result') finalResponse = data as AgentChatResponse
    onEvent?.({ event: eventName, data })
  }
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parsed = parseSseBuffer(buffer)
    buffer = parsed.rest
    for (const raw of parsed.events) handleRaw(raw.event || 'message', raw.data)
  }
  // flush decoder / trailing event（服务端每条事件以 \n\n 结束；这里只做稳健兜底）
  buffer += decoder.decode()
  if (buffer.trim()) {
    for (const raw of parseSseBuffer(`${buffer}\n\n`).events) handleRaw(raw.event || 'message', raw.data)
  }
  if (!finalResponse) throw new ApiError('STREAM_INCOMPLETE', 'Agent 流式响应未包含最终结果', {}, '', 0)
  return finalResponse
}
