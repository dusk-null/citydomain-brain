import { apiGet, apiPost } from './http'
import type {
  CandidatePayload,
  CreateAnalysisPayload,
  CreateAnalysisResponse,
  LayerPayload,
  LayersResponse,
  TaskRecord,
} from './types'

export function createAnalysis(payload: CreateAnalysisPayload): Promise<CreateAnalysisResponse> {
  return apiPost<CreateAnalysisResponse>('/analyses', payload)
}

export function getTask(taskId: string): Promise<TaskRecord> {
  return apiGet<TaskRecord>(`/tasks/${encodeURIComponent(taskId)}`)
}

export function cancelTask(taskId: string): Promise<{ taskId: string; status: string }> {
  return apiPost<{ taskId: string; status: string }>(`/tasks/${encodeURIComponent(taskId)}/cancel`)
}

export function submitClarification(taskId: string, answers: Record<string, any>): Promise<TaskRecord> {
  return apiPost<TaskRecord>(`/tasks/${encodeURIComponent(taskId)}/clarifications`, { answers })
}

export function getResult(taskId: string): Promise<Record<string, any>> {
  return apiGet<Record<string, any>>(`/tasks/${encodeURIComponent(taskId)}/result`)
}

export function getCandidates(taskId: string): Promise<CandidatePayload> {
  return apiGet<CandidatePayload>(`/tasks/${encodeURIComponent(taskId)}/candidates`)
}

export function getLayers(taskId: string): Promise<LayersResponse> {
  return apiGet<LayersResponse>(`/tasks/${encodeURIComponent(taskId)}/layers`)
}

export function getLayerByUrl(url: string): Promise<LayerPayload> {
  // 后端返回的图层 url 形如 /api/v1/tasks/{id}/layers/{layerId}，统一 http 实例 baseURL 为 /api/v1
  const path = url.startsWith('/api/v1') ? url.slice('/api/v1'.length) : url
  return apiGet<LayerPayload>(path)
}
