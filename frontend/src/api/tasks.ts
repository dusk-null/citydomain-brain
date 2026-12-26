import { apiGet, apiPost, ApiError, apiAuthHeaders } from './http'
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

export interface TaskHistoryItem {
  taskId: string
  sessionId?: string
  status: string
  applicationType?: string
  createdAt?: string
  finishedAt?: string | null
  requestedDataMode?: string
  effectiveDataMode?: string | null
  regionId?: string
  regionName?: string
  regionType?: string
  regionGeometryType?: string | null
  regionAreaSquareMeters?: number | null
  regionVertexCount?: number | null
  userPrompt?: string
  displayPrompt?: string
  requestedNewFacilityCount?: number | null
  requestedNewFacilityCountSource?: string | null
  serviceThresholdMeters?: number | null
  suggestedFacilityCount?: number | null
  suggestedFacilityCountSource?: string | null
  candidateCount?: number | null
  selectedFacilityCount?: number | null
  areaCoverageRatio?: number | null
  demandBaselineCoverageRatio?: number | null
  walkingBaselineCoverageRatio?: number | null
  hasResult?: boolean
  errorCode?: string | null
  errorMessage?: string | null
}

export interface TaskHistoryResponse {
  items: TaskHistoryItem[]
  total: number
  limit: number
  offset: number
}

export function listTaskHistory(limit = 20, offset = 0, sessionId?: string | null): Promise<TaskHistoryResponse> {
  const query =
    `limit=${encodeURIComponent(String(limit))}&offset=${encodeURIComponent(String(offset))}` +
    (sessionId ? `&sessionId=${encodeURIComponent(sessionId)}` : '')
  return apiGet<TaskHistoryResponse>(`/tasks?${query}`)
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

export type ReportExportFormat = 'md' | 'docx' | 'pdf' | 'json'

export interface DownloadedReport {
  blob: Blob
  filename: string
  format: ReportExportFormat
}

/** 下载任务分析报告（Markdown / Word / PDF / JSON）；失败统一抛 ApiError。 */
export async function downloadTaskReport(taskId: string, format: ReportExportFormat): Promise<DownloadedReport> {
  let response: Response
  try {
    response = await fetch(`/api/v1/tasks/${encodeURIComponent(taskId)}/export?format=${encodeURIComponent(format)}`, {
      headers: { ...apiAuthHeaders() },
    })
  } catch {
    throw new ApiError('NETWORK_ERROR', '无法连接后端服务，导出失败；请确认后端已启动', {}, '', 0)
  }
  if (!response.ok) {
    let body: Record<string, any> | null = null
    try {
      body = (await response.json()) as Record<string, any>
    } catch {
      body = null
    }
    if (body && body.success === false) {
      throw new ApiError(
        String(body.code || `HTTP_${response.status}`),
        String(body.message || '导出报告失败'),
        (body.details as Record<string, any>) || {},
        String(body.requestId || ''),
        response.status,
      )
    }
    throw new ApiError(`HTTP_${response.status}`, `导出报告失败（HTTP ${response.status}）`, {}, '', response.status)
  }
  const blob = await response.blob()
  const disposition = response.headers.get('Content-Disposition') || ''
  const matched = /filename="?([^";]+)"?/i.exec(disposition)
  const filename = matched?.[1] || `${taskId}-report.${format}`
  return { blob, filename, format }
}
