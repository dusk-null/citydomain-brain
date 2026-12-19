/** 任务事件流的纯逻辑：请求头组装、鉴权错误终止判定、事件去重。不依赖 Vue/Pinia，可直接单测。 */

const AUTH_FAILURE_CODES: ReadonlySet<string> = new Set([
  'AUTH_REQUIRED',
  'AUTH_INVALID',
  'FORBIDDEN',
  'FORBIDDEN_ROLE',
  'HTTP_401',
  'HTTP_403',
])

export function isAuthFailureCode(code: string | null | undefined): boolean {
  return Boolean(code && AUTH_FAILURE_CODES.has(code))
}

/** 任务事件流与普通 REST/Agent 流使用同一份 apiAuthHeaders() 产出，避免重复维护 Token 逻辑。 */
export function buildTaskStreamHeaders(authHeaders: Record<string, string>): Record<string, string> {
  return { Accept: 'text/event-stream', ...authHeaders }
}

/** true=首次见到该 eventId；false=重复事件，调用方应忽略，避免重连后重复处理。 */
export function registerTaskEvent(seen: Set<string>, eventId: string): boolean {
  if (seen.has(eventId)) return false
  seen.add(eventId)
  return true
}

/** 鉴权错误（401/403）不得自动重连；网络/未知错误保留重连能力。 */
export function shouldReconnectTaskStream(code: string | null | undefined): boolean {
  return !isAuthFailureCode(code) && code !== 'TASK_NOT_FOUND'
}
