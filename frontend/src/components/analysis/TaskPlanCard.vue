<script setup lang="ts">
import { computed } from 'vue'

import type { TaskPlanOrchestrationDecision, TaskPlan, TaskPlanRevision } from '@/api/types'

const props = defineProps<{ plan: TaskPlan }>()

const MODE_LABEL: Record<string, string> = {
  RUN: '执行',
  BASELINE_ONLY: '仅基线',
  SKIP: '跳过',
}

const REVISION_LABEL: Record<string, string> = {
  DATA_SOURCE_SWITCH: '数据源切换',
  LAYER_PLAN: '图层顺序',
  STEP_REORDER: '节点重排',
  STEP_SKIP: '跳过节点',
  NODE_RETRY: '失败重试',
  SOURCE_PREFERENCE: '数据源偏好',
}

const DECISION_ACTION_LABEL: Record<string, string> = {
  next: '继续',
  skip: '跳过',
  reorder: '重排',
  retry: '重试',
  fail: '不重试',
}

const DECISION_SOURCE_LABEL: Record<string, string> = {
  LLM: 'LLM',
  DETERMINISTIC: '确定性',
}

const steps = computed(() => (Array.isArray(props.plan.steps) ? props.plan.steps : []))
const revisions = computed<TaskPlanRevision[]>(() => (Array.isArray(props.plan.revisions) ? props.plan.revisions : []))
const orchestration = computed(() => props.plan.orchestration ?? {})
const decisions = computed<TaskPlanOrchestrationDecision[]>(() =>
  Array.isArray(orchestration.value.decisions) ? orchestration.value.decisions : [],
)
const llmDecisionCount = computed(() => decisions.value.filter((item) => item.source === 'LLM').length)
const sources = computed(() => props.plan.dataSources ?? {})
const layerPlan = computed(() => props.plan.layerPlan ?? { layerOrder: [], omitted: [] })
const layerOrder = computed<string[]>(() =>
  Array.isArray(layerPlan.value.layerOrder) ? layerPlan.value.layerOrder : [],
)
const omittedLayers = computed<string[]>(() => (Array.isArray(layerPlan.value.omitted) ? layerPlan.value.omitted : []))
const revisionCount = computed(() => {
  const value = Number(props.plan.revision ?? revisions.value.length)
  return Number.isFinite(value) ? Math.max(0, value) : revisions.value.length
})

function modeLabel(mode: string): string {
  return MODE_LABEL[mode] ?? mode
}

function revisionKindLabel(kind: string): string {
  return REVISION_LABEL[kind] ?? kind
}

function revisionDetail(item: TaskPlanRevision): string {
  if (item.kind === 'DATA_SOURCE_SWITCH') {
    const count = item.featureCount !== undefined ? `（${item.featureCount} 个设施）` : ''
    return `${item.fromSource ?? '主源'} → ${item.toSource ?? '备用源'}${count}：${item.reason}`
  }
  if (item.kind === 'LAYER_PLAN') {
    const order = Array.isArray(item.layerOrder) ? item.layerOrder.join(' → ') : ''
    const omitted = Array.isArray(item.omitted) && item.omitted.length ? `；未生成：${item.omitted.join('、')}` : ''
    return `${order || item.reason}${omitted}`
  }
  if (item.kind === 'STEP_REORDER' && item.fromNode && item.toNode) {
    return `原定 ${item.fromNode} → 改为先执行 ${item.toNode}：${item.reason}`
  }
  if (item.kind === 'NODE_RETRY' && item.toSource) {
    return `${item.fromSource ?? 'AUTO'} → ${item.toSource}（错误 ${item.errorCode ?? '—'}）：${item.reason}`
  }
  return item.reason
}

function decisionActionLabel(action?: string): string {
  return DECISION_ACTION_LABEL[action ?? ''] ?? action ?? '决策'
}

function decisionSourceLabel(source?: string): string {
  return DECISION_SOURCE_LABEL[source ?? ''] ?? source ?? '未知'
}

function decisionDetail(item: TaskPlanOrchestrationDecision): string {
  const source =
    item.sourcePreference && item.sourcePreference !== 'AUTO' ? `数据源偏好 ${item.sourcePreference}；` : ''
  if (item.action === 'retry') {
    const target = item.toSource || item.sourcePreference || '—'
    const code = item.errorCode ? `（${item.errorCode}）` : ''
    return `${item.afterNode} 失败${code} → 切换 ${target} 重试：${item.reason ?? ''}`
  }
  if (item.action === 'reorder' && item.nextNode) {
    const original = item.deterministicNext ? `原定 ${item.deterministicNext}，` : ''
    return `${item.afterNode} 之后${original}改选 ${item.nextNode}：${source}${item.reason ?? ''}`
  }
  if (item.action === 'skip' && item.nextNode) {
    return `${item.afterNode} 之后跳过中间节点到 ${item.nextNode}：${source}${item.reason ?? ''}`
  }
  const target = item.nextNode ? ` → ${item.nextNode}` : ''
  const fallback = item.fallbackReason ? `（回退：${item.fallbackReason}）` : ''
  return `${item.afterNode}${target}：${source}${item.reason ?? ''}${fallback}`
}
</script>

<template>
  <section class="plan-card" aria-label="任务内执行编排" data-testid="task-plan-card">
    <header class="pc-head">
      <div class="pc-title">
        <span class="pc-icon" aria-hidden="true">
          <svg viewBox="0 0 20 20" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6">
            <path d="M4 5h12M4 10h8M4 15h5" stroke-linecap="round" />
            <circle cx="15" cy="13" r="2.2" />
          </svg>
        </span>
        任务内执行编排
        <span class="pc-version">{{ plan.version }}</span>
      </div>
      <div class="pc-badges">
        <span v-if="plan.coverageOnly" class="badge-plan badge-warn" data-testid="task-plan-coverage-only"
          >仅分析现状 · 跳过组合优化</span
        >
        <span v-else-if="plan.optimizationMode" class="badge-plan badge-ok"
          >组合优化 · {{ plan.optimizationMode }}</span
        >
        <span v-if="revisionCount" class="badge-plan badge-neutral" data-testid="task-plan-revision-count"
          >运行期修订 {{ revisionCount }} 次</span
        >
        <span v-if="decisions.length" class="badge-plan badge-neutral" data-testid="task-plan-orchestration-count"
          >节点级自主编排 {{ decisions.length }} 步<template v-if="llmDecisionCount"
            >（LLM {{ llmDecisionCount }}）</template
          ></span
        >
      </div>
    </header>

    <p class="pc-note">{{ plan.note }}</p>

    <ol class="pc-steps" data-testid="task-plan-steps">
      <li
        v-for="step in steps"
        :key="step.step"
        class="pc-step"
        :class="[`mode-${step.mode}`, { 'is-skipped': step.mode === 'SKIP' }]"
        :data-testid="`task-plan-step-${step.node}`"
      >
        <span class="pc-step-no">{{ step.step }}</span>
        <div class="pc-step-body">
          <div class="pc-step-line">
            <strong class="pc-step-title">{{ step.title || step.node }}</strong>
            <span class="pc-mode" :class="`mode-${step.mode}`">{{ modeLabel(step.mode) }}</span>
          </div>
          <code class="pc-node">{{ step.node }}</code>
          <p class="pc-reason">{{ step.reason }}</p>
        </div>
      </li>
    </ol>

    <div v-if="sources.primaryPOI || sources.sourceOrder?.length" class="pc-section">
      <h4>数据源与切换策略</h4>
      <div class="pc-source-grid">
        <div>
          <span>请求数据模式</span><b>{{ sources.requestedDataMode ?? '—' }}</b>
        </div>
        <div>
          <span>主 POI 源</span><b>{{ sources.primaryPOI ?? '—' }}</b>
        </div>
        <div>
          <span>备用真实源</span><b>{{ sources.secondaryPOI || '—' }}</b>
        </div>
        <div>
          <span>环境/路网源</span><b>{{ sources.environment ?? '—' }}</b>
        </div>
      </div>
      <div v-if="sources.sourceOrder?.length" class="pc-chips">
        <span class="pc-chips-label">尝试顺序：</span>
        <span v-for="(source, index) in sources.sourceOrder" :key="source" class="pc-chip mono">
          {{ index > 0 ? '→ ' : '' }}{{ source }}
        </span>
      </div>
      <p v-if="sources.switchPolicy" class="pc-policy">{{ sources.switchPolicy }}</p>
    </div>

    <div v-if="revisions.length" class="pc-section" data-testid="task-plan-revisions">
      <h4>运行期修订</h4>
      <ul class="pc-revisions">
        <li v-for="item in revisions" :key="item.revision" :data-testid="`task-plan-revision-${item.revision}`">
          <span class="pc-rev-no">#{{ item.revision }}</span>
          <span class="pc-rev-kind" :class="`kind-${item.kind}`">{{ revisionKindLabel(item.kind) }}</span>
          <span class="pc-rev-node mono">{{ item.node }}</span>
          <span class="pc-rev-detail">{{ revisionDetail(item) }}</span>
        </li>
      </ul>
    </div>

    <div v-if="decisions.length" class="pc-section" data-testid="task-plan-orchestration">
      <h4>节点级自主编排</h4>
      <p v-if="orchestration.note" class="pc-policy">{{ orchestration.note }}</p>
      <ul class="pc-revisions">
        <li v-for="(item, index) in decisions" :key="index" :data-testid="`task-plan-decision-${index}`">
          <span class="pc-rev-kind" :class="item.source === 'LLM' ? 'kind-LLM' : ''">{{
            decisionSourceLabel(item.source)
          }}</span>
          <span class="pc-rev-kind" :class="`kind-${item.action}`">{{ decisionActionLabel(item.action) }}</span>
          <span class="pc-rev-detail">{{ decisionDetail(item) }}</span>
        </li>
      </ul>
    </div>

    <div v-if="layerOrder.length || omittedLayers.length" class="pc-section" data-testid="task-plan-layers">
      <h4>图层生成顺序</h4>
      <div class="pc-chips">
        <span class="pc-chips-label">顺序：</span>
        <span v-for="(layerId, index) in layerOrder" :key="layerId" class="pc-chip mono" data-testid="task-plan-layer">
          {{ index + 1 }}. {{ layerId }}
        </span>
      </div>
      <div v-if="omittedLayers.length" class="pc-chips pc-omitted">
        <span class="pc-chips-label">未生成：</span>
        <span v-for="layerId in omittedLayers" :key="layerId" class="pc-chip mono is-omitted">{{ layerId }}</span>
      </div>
      <p v-if="layerPlan.policy" class="pc-policy">{{ layerPlan.policy }}</p>
    </div>
  </section>
</template>

<style scoped>
.plan-card {
  border: 1px solid var(--border);
  border-radius: 12px;
  background: #ffffff;
  box-shadow: var(--shadow-sm);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.pc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
}
.pc-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 800;
  color: var(--text);
}
.pc-icon {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  background: #e0e7ff;
  color: #3730a3;
}
.pc-version {
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 600;
  color: var(--muted);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 1px 6px;
}
.pc-badges {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}
.badge-plan {
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 9.5px;
  font-weight: 700;
  white-space: nowrap;
}
.badge-warn {
  background: #fef3c7;
  color: #92400e;
}
.badge-ok {
  background: #d1fae5;
  color: #047857;
}
.badge-neutral {
  background: #e0e7ff;
  color: #3730a3;
}
.pc-note {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--muted);
}
.pc-steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 6px;
}
.pc-step {
  display: flex;
  gap: 7px;
  align-items: flex-start;
  padding: 6px 7px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: #fbfdff;
}
.pc-step.is-skipped {
  background: #f8fafc;
  border-style: dashed;
  opacity: 0.82;
}
.pc-step-no {
  flex: none;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border-radius: 999px;
  background: var(--panel-tint, #eef4fb);
  color: var(--primary);
  font-size: 9px;
  font-weight: 800;
  font-family: var(--font-mono);
}
.pc-step-body {
  flex: 1;
  min-width: 0;
}
.pc-step-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pc-step-title {
  font-size: 10.5px;
  font-weight: 700;
  color: var(--text);
}
.pc-mode {
  flex: none;
  border-radius: 999px;
  padding: 1px 6px;
  font-size: 9px;
  font-weight: 800;
  background: #e2e8f0;
  color: #475569;
}
.pc-mode.mode-RUN {
  background: #d1fae5;
  color: #047857;
}
.pc-mode.mode-BASELINE_ONLY {
  background: #e0e7ff;
  color: #3730a3;
}
.pc-mode.mode-SKIP {
  background: #fee2e2;
  color: #b91c1c;
}
.pc-node {
  display: block;
  margin-top: 2px;
  font-family: var(--font-mono);
  font-size: 9px;
  color: #64748b;
}
.pc-reason {
  margin: 2px 0 0;
  font-size: 10px;
  line-height: 1.5;
  color: #334155;
}
.pc-section {
  border-top: 1px dashed var(--border);
  padding-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.pc-section h4 {
  margin: 0;
  font-size: 10.5px;
  font-weight: 800;
  color: var(--text);
}
.pc-source-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 4px 10px;
}
.pc-source-grid div {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.pc-source-grid span {
  font-size: 9px;
  color: var(--muted);
}
.pc-source-grid b {
  font-size: 10px;
  font-weight: 700;
  color: var(--text-2, #334155);
  word-break: break-all;
}
.pc-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.pc-chips-label {
  font-size: 9.5px;
  color: var(--muted);
}
.pc-chip {
  font-size: 9px;
  padding: 1px 6px;
  border-radius: 6px;
  background: #f1f5f9;
  color: #334155;
  border: 1px solid #e2e8f0;
}
.pc-chip.is-omitted {
  background: transparent;
  border-style: dashed;
  color: #94a3b8;
  text-decoration: line-through;
}
.pc-policy {
  margin: 0;
  font-size: 10px;
  line-height: 1.5;
  color: var(--muted);
}
.pc-revisions {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.pc-revisions li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px;
  font-size: 10px;
  line-height: 1.5;
}
.pc-rev-no {
  font-family: var(--font-mono);
  color: var(--muted);
  font-weight: 700;
}
.pc-rev-kind {
  font-weight: 800;
  color: #3730a3;
  background: #e0e7ff;
  border-radius: 6px;
  padding: 0 5px;
  font-size: 9.5px;
}
.pc-rev-kind.kind-DATA_SOURCE_SWITCH {
  color: #92400e;
  background: #fef3c7;
}
.pc-rev-kind.kind-LLM,
.pc-rev-kind.kind-reorder,
.pc-rev-kind.kind-retry {
  color: #065f46;
  background: #d1fae5;
}
.pc-rev-kind.kind-skip,
.pc-rev-kind.kind-fail {
  color: #92400e;
  background: #fef3c7;
}
.pc-rev-node {
  font-size: 9px;
  color: #64748b;
}
.pc-rev-detail {
  color: #334155;
  word-break: break-word;
}
</style>
