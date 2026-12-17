import { apiPost } from './http'
import type { ClarificationField, DataMode, ParameterSource, ParameterValue, RegionRecord } from './types'

export type AgentRegionIntentType = 'ADMINISTRATIVE' | 'ADDRESS_BUFFER' | 'DRAWING_REFERENCE' | 'NONE'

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
  message?: string
  currentRegionId?: string | null
  context?: AgentParseContext
  /** 用户点击「开始分析」确认按钮：true 时可不传 message */
  confirm?: boolean
  dataMode?: DataMode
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
  draft?: AgentDraftPayload | null
  uiEvents?: AgentUiEvent[]
  skillCalls?: AgentSkillCall[]
  workflow?: AgentChatWorkflow
  taskCreated?: AgentTaskCreated | null
  plannedSkills?: string[]
  capabilityPlan?: Record<string, any>
  updatedAt?: string
}

/** 对话式 Agent 主接口（LangGraph 对话图：解析 → 区域 Skill/参数治理 → 确认 → task.create_analysis）。 */
export function chatWithAgent(payload: AgentChatPayload): Promise<AgentChatResponse> {
  return apiPost<AgentChatResponse>('/agent/chat', payload)
}
