import { apiPost } from './http'
import type { ClarificationField, ParameterSource, ParameterValue, RegionRecord } from './types'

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
  return apiPost<AgentParseResponse>('/agent/parse', payload)
}
