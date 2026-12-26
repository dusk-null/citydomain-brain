import type { ParameterSource, RegionType, TaskStatus } from '@/api/types'

export const STATUS_LABEL: Record<TaskStatus, string> = {
  QUEUED: '排队中',
  RUNNING: '分析中',
  WAITING_CLARIFICATION: '等待澄清',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

export const STAGE_LABEL: Record<string, string> = {
  QUEUED: '排队中',
  PARSING_INTENT: '解析需求意图',
  RESOLVING_PARAMETERS: '参数治理与来源合并',
  WAITING_CLARIFICATION: '等待补充参数',
  PLANNING: '能力规划',
  ACQUIRING_REGION: '解析分析区域',
  ACQUIRING_DATA: '获取外部空间数据',
  NORMALIZING_DATA: '坐标纠正与数据标准化',
  DETECTING_ENVIRONMENT: '环境感知与路网诊断',
  SELECTING_ALGORITHM: '选择已注册算法',
  COVERAGE_ANALYSIS: '欧氏覆盖分析',
  GENERATING_CANDIDATES: '需求代理网格与候选点评分',
  OPTIMIZING: 'MCLP 组合优化',
  BUILDING_EVIDENCE: '构建证据包',
  GENERATING_EXPLANATION: '生成证据化解释',
  PERSISTING_RESULT: '保存结果与图层',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

export const REGION_TYPE_TEXT: Record<RegionType, string> = {
  ADMINISTRATIVE: '行政区',
  ADDRESS_BUFFER: '地址 + 半径',
  USER_DRAWING: '地图绘制',
}

export const DATA_MODE_TEXT: Record<string, string> = {
  REAL: '真实数据 REAL',
  MOCK: '模拟数据 MOCK',
}

export const SOURCE_TEXT: Record<ParameterSource, string> = {
  USER_EXPLICIT: '用户显式输入',
  LLM_PARSED: '需求解析值',
  AUTO_ESTIMATED: '自动评估·面积配额法',
  APPLICATION_DEFAULT: '行业应用默认值',
}

export const SOURCE_COLOR: Record<ParameterSource, string> = {
  USER_EXPLICIT: '#2563eb',
  LLM_PARSED: '#7c3aed',
  AUTO_ESTIMATED: '#0d9488',
  APPLICATION_DEFAULT: '#64748b',
}

export const LAYER_COLORS: Record<string, { stroke: string; fill: string }> = {
  region: { stroke: '#0f172a', fill: 'rgba(15, 23, 42, 0.03)' },
  coverage: { stroke: '#2563eb', fill: 'rgba(37, 99, 235, 0.22)' },
  uncovered_areas: { stroke: '#ea580c', fill: 'rgba(249, 115, 22, 0.38)' },
  facilities: { stroke: '#ffffff', fill: '#dc2626' },
  candidates: { stroke: '#ffffff', fill: '#f59e0b' },
  candidate_service_areas: { stroke: '#059669', fill: 'rgba(16, 185, 129, 0.10)' },
  roads: { stroke: '#94a3b8', fill: 'none' },
  waterways: { stroke: '#38bdf8', fill: 'rgba(125, 211, 252, 0.55)' },
  bridges: { stroke: '#7c3aed', fill: 'none' },
}

export function formatPercent(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return `${(value * 100).toFixed(digits)}%`
}

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return value.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function formatAreaSquareMeters(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)} km²`
  return `${value.toLocaleString('zh-CN', { maximumFractionDigits: 0 })} m²`
}

export function formatCoordinate(lng: number | null | undefined, lat: number | null | undefined): string {
  if (lng === null || lng === undefined || lat === null || lat === undefined) return '—'
  return `${lng.toFixed(6)}, ${lat.toFixed(6)}`
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function formatDurationMs(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (value < 1000) return `${value.toFixed(0)} ms`
  return `${(value / 1000).toFixed(2)} s`
}

export function stageText(stage: string | null | undefined): string {
  if (!stage) return '—'
  return STAGE_LABEL[stage] ?? stage
}

export function statusText(status: TaskStatus | string): string {
  return STATUS_LABEL[status as TaskStatus] ?? status
}

/** Shared badge tone for task lifecycle statuses (used by progress/history cards). */
export function statusBadgeClass(status: TaskStatus | string | null | undefined): string {
  switch (status) {
    case 'COMPLETED':
      return 'badge-green'
    case 'FAILED':
      return 'badge-red'
    case 'WAITING_CLARIFICATION':
      return 'badge-amber'
    case 'CANCELLED':
      return 'badge-gray'
    default:
      return 'badge-blue'
  }
}

export function dataModeText(mode: string | null | undefined): string {
  if (!mode) return '—'
  return DATA_MODE_TEXT[mode] ?? mode
}

export function regionTypeText(type: RegionType | string): string {
  return REGION_TYPE_TEXT[type as RegionType] ?? type
}

export function shortId(id: string | null | undefined, length = 10): string {
  if (!id) return '—'
  return id.length > length ? `${id.slice(0, length)}…` : id
}
