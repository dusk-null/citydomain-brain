/** 统一 HTTP Client：超时、错误码、requestId 与 Axios 实例集中管理。 */
import axios, { AxiosError, type AxiosRequestConfig } from 'axios'

import type { ApiEnvelope, ApiErrorBody } from './types'

export class ApiError extends Error {
  readonly code: string
  readonly details: Record<string, any>
  readonly requestId: string
  readonly status: number

  constructor(code: string, message: string, details: Record<string, any> = {}, requestId = '', status = 0) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.details = details
    this.requestId = requestId
    this.status = status
  }
}

export function newRequestId(): string {
  const random = Math.random().toString(16).slice(2, 10)
  return `web_${Date.now().toString(36)}_${random}`
}

export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  if (axios.isAxiosError(error)) {
    const axiosError = error as AxiosError<Partial<ApiErrorBody> | undefined>
    const response = axiosError.response
    const body = response?.data
    if (response && body && body.success === false) {
      return new ApiError(
        body.code || `HTTP_${response.status}`,
        body.message || '请求失败',
        body.details || {},
        body.requestId || response.headers?.['x-request-id'] || '',
        response.status,
      )
    }
    if (axiosError.code === 'ECONNABORTED' || axiosError.code === 'ETIMEDOUT') {
      return new ApiError('TIMEOUT', '请求超时，请稍后重试或检查数据源耗时', {}, '', 0)
    }
    if (!response) {
      return new ApiError('NETWORK_ERROR', '无法连接后端服务，请确认后端已在 127.0.0.1:8000 启动且仅运行单 Worker', {}, '', 0)
    }
    return new ApiError(`HTTP_${response.status}`, `请求失败（HTTP ${response.status}）`, {}, '', response.status)
  }
  if (error instanceof Error) return new ApiError('UNKNOWN_ERROR', error.message)
  return new ApiError('UNKNOWN_ERROR', '未知错误')
}

const http = axios.create({
  baseURL: '/api/v1',
  timeout: 120_000,
  headers: { Accept: 'application/json' },
})

export function apiAuthHeaders(): Record<string, string> {
  const token = String((import.meta.env as Record<string, string | undefined>).VITE_API_TOKEN || '').trim()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

http.interceptors.request.use((config) => {
  const requestId = newRequestId()
  config.headers.set('X-Request-Id', requestId)
  for (const [key, value] of Object.entries(apiAuthHeaders())) config.headers.set(key, value)
  return config
})

async function unwrap<T>(promise: Promise<{ data: ApiEnvelope<T> }>): Promise<T> {
  try {
    const response = await promise
    return response.data.data
  } catch (error) {
    throw toApiError(error)
  }
}

export function apiGet<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
  return unwrap<T>(http.get<ApiEnvelope<T>>(url, config))
}

export function apiPost<T>(url: string, body?: unknown, config?: AxiosRequestConfig): Promise<T> {
  return unwrap<T>(http.post<ApiEnvelope<T>>(url, body, config))
}

export function apiErrorMessage(error: unknown): string {
  const apiError = toApiError(error)
  return apiError.requestId ? `${apiError.message}（${apiError.code} · ${apiError.requestId}）` : `${apiError.message}（${apiError.code}）`
}
