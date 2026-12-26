/** 步行坡度分级、配色与地图悬浮提示（坡度图层与图例共用）。 */

export type SlopeBucket = 'FLAT' | 'GENTLE' | 'MODERATE' | 'STEEP'

export const SLOPE_BUCKETS: Array<{ key: SlopeBucket; label: string; color: string }> = [
  { key: 'FLAT', label: '平缓 <2%', color: '#16a34a' },
  { key: 'GENTLE', label: '缓坡 2–5%', color: '#eab308' },
  { key: 'MODERATE', label: '中坡 5–8%', color: '#f97316' },
  { key: 'STEEP', label: '陡坡 ≥8%', color: '#dc2626' },
]

const SLOPE_COLORS: Record<string, string> = Object.fromEntries(SLOPE_BUCKETS.map((item) => [item.key, item.color]))
const SLOPE_LABELS: Record<string, string> = Object.fromEntries(SLOPE_BUCKETS.map((item) => [item.key, item.label]))

export function slopeColor(bucket: string): string {
  return SLOPE_COLORS[bucket] ?? '#94a3b8'
}

export function slopeBucketLabel(bucket: string): string {
  return SLOPE_LABELS[bucket] ?? SLOPE_LABELS.FLAT
}

export function slopeSourceLabel(source: string): string {
  if (source === 'DEM_SAMPLED') return 'DEM 高程采样'
  if (source === 'TAGGED') return 'OSM incline 标签'
  if (source === 'FLAT') return '平地（0%，未采样或无坡度）'
  return source || '未知'
}

function directionLabel(direction: string): string {
  if (direction === 'UP') return '上坡'
  if (direction === 'DOWN') return '下坡'
  return '平地'
}

export function slopeTooltip(props: Record<string, any>): { title: string; lines: string[] } {
  const percent = Number(props.slopePercent ?? 0)
  const bucket = String(props.slopeBucket || 'FLAT')
  const source = String(props.slopeSource || 'FLAT')
  const title = `${props.highway || '步行道路'} · 坡度 ${percent.toFixed(1)}%（${slopeBucketLabel(bucket)}）`
  const lines: string[] = [`坡度来源：${props.sourceLabel || slopeSourceLabel(source)}`]
  const delta = props.demElevationDeltaMeters
  if (delta !== null && delta !== undefined && Number.isFinite(Number(delta))) {
    lines.push(`DEM 端点高差：${Number(delta).toFixed(1)} m`)
  }
  if (props.slopeDirection) lines.push(`方向：${directionLabel(String(props.slopeDirection))} · 长度 ${Math.round(Number(props.lengthMeters ?? 0))} m`)
  else lines.push(`长度：${Math.round(Number(props.lengthMeters ?? 0))} m`)
  if (props.steps) lines.push('含台阶（地形系数 2.2）')
  if (Number(props.crossingWaitSeconds ?? 0) > 0) lines.push(`过街等待：${Number(props.crossingWaitSeconds).toFixed(0)} s`)
  if (props.trafficStatus) lines.push(`车行路况代理：${String(props.trafficStatus)}`)
  lines.push('坡度非实测，来自 OSM incline 标签或公共 DEM 估算；平地段按 0% 显示')
  return { title, lines }
}
