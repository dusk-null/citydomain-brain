/** 与后端 app/domain/events.py EVENT_TYPES 同源的 SSE 事件注册表（契约测试校验一致性）。 */

export const EVENT_TYPES = [
  'task_started',
  'region_resolved',
  'parameter_resolution_completed',
  'clarification_required',
  'data_acquisition_started',
  'data_acquisition_completed',
  'spatial_data_normalized',
  'environment_detected',
  'algorithm_selected',
  'coverage_analysis_completed',
  'candidates_generated',
  'optimization_completed',
  'layer_ready',
  'task_completed',
  'task_failed',
  'task_cancelled',
  'data_mode_fallback',
  'task_plan_created',
  'task_plan_revised',
] as const

export type KnownEventType = (typeof EVENT_TYPES)[number]

export const KNOWN_EVENT_TYPE_SET: ReadonlySet<string> = new Set(EVENT_TYPES)

export const TERMINAL_EVENT_TYPES: ReadonlySet<string> = new Set(['task_completed', 'task_failed', 'task_cancelled'])

export const EVENT_LABELS: Record<KnownEventType, string> = {
  task_started: '任务开始',
  region_resolved: '区域已解析',
  parameter_resolution_completed: '参数治理完成',
  clarification_required: '需要澄清参数',
  data_acquisition_started: '开始获取数据',
  data_acquisition_completed: '数据获取完成',
  spatial_data_normalized: '空间数据标准化',
  environment_detected: '环境感知完成',
  algorithm_selected: '已选择算法',
  coverage_analysis_completed: '覆盖分析完成',
  candidates_generated: '候选点已生成',
  optimization_completed: '组合优化完成',
  layer_ready: '图层就绪',
  task_completed: '任务完成',
  task_failed: '任务失败',
  task_cancelled: '任务已取消',
  data_mode_fallback: '数据模式降级为 MOCK',
  task_plan_created: '任务内执行计划已生成',
  task_plan_revised: '任务内执行计划已修订',
}

export function eventLabel(eventType: string): string {
  return EVENT_LABELS[eventType as KnownEventType] ?? eventType
}
