<script setup lang="ts">
import { computed } from 'vue'

import type { WhatIfScenario } from '@/api/types'
import { formatDurationMs, formatNumber, formatPercent } from '@/utils/format'

const props = defineProps<{
  scenarios: WhatIfScenario[]
  baselineRatio: number
  totalDemandWeight: number
  baselineCoveredWeight: number
  requestedCount: number
}>()

const hasAny = computed(() => props.scenarios.length > 0)
const statusLabel: Record<string, string> = {
  OPTIMAL: '最优',
  FEASIBLE: '可行解（未证明最优）',
  INFEASIBLE: '不可行',
  TIMEOUT: '超时',
  MODEL_INVALID: '模型无效',
  NO_CANDIDATES: '无候选点',
  NO_UNMET_DEMAND: '无未满足需求',
  NO_COVERAGE_GAIN: '候选点覆盖增益为 0',
  INVALID_INPUT: '非法输入',
}

function statusBadgeClass(status: string, hasSolution: boolean): string {
  if (!hasSolution) return 'badge-red'
  return status === 'OPTIMAL' ? 'badge-green' : 'badge-amber'
}

function statusText(status: string): string {
  return statusLabel[status] ?? status
}
</script>

<template>
  <div class="whatif">
    <div class="whatif-baseline">
      <div class="wb-cell">
        <span>基线（仅既有药店）</span>
        <b>{{ formatPercent(baselineRatio) }}</b>
      </div>
      <div class="wb-cell">
        <span>需求代理总权重</span>
        <b>{{ formatNumber(totalDemandWeight, 2) }}</b>
      </div>
      <div class="wb-cell">
        <span>基线已覆盖权重</span>
        <b>{{ formatNumber(baselineCoveredWeight, 2) }}</b>
      </div>
    </div>

    <div v-if="!hasAny" class="empty-state">
      <strong>没有可用的 What-if 方案结果</strong>
      <span>本次任务未生成候选点或未启用组合优化（例如仅分析现状 newFacilityCount=0），无法对不同新增数量方案做组合优化比较。</span>
    </div>

    <div v-else class="scenario-list">
      <article
        v-for="scenario in scenarios"
        :key="scenario.facilityCount"
        class="whatif-scenario"
        :class="{ current: scenario.facilityCount === requestedCount }"
      >
        <header class="scenario-head">
          <div class="scenario-title">
            <span class="fac-count">{{ scenario.facilityCount }}</span>
            <span>新增 {{ scenario.facilityCount }} 家</span>
            <span v-if="scenario.facilityCount === requestedCount" class="badge badge-blue">本次请求</span>
          </div>
          <span class="badge" :class="statusBadgeClass(scenario.status, scenario.hasSolution)">{{ statusText(scenario.status) }}</span>
        </header>
        <div class="scenario-sub">
          <span class="mono">{{ scenario.status }}</span>
          <span v-if="scenario.selectedCount !== scenario.facilityCount">实际选中 {{ scenario.selectedCount }} 个</span>
          <span class="mono">耗时 {{ formatDurationMs(scenario.solveTimeMs) }} · gap {{ scenario.gap === null ? '—' : scenario.gap }}</span>
        </div>

        <div class="scenario-selected">
          <template v-if="scenario.hasSolution">
            <span v-for="id in scenario.selectedCandidateIds" :key="id" class="cand-pill mono">{{ id }}</span>
            <span v-if="!scenario.selectedCandidateIds.length" class="muted small">无选中候选点（无边际覆盖增益）</span>
          </template>
          <span v-else class="muted small">无可行解，不能给出覆盖变化结论</span>
        </div>

        <div v-if="scenario.hasSolution" class="scenario-metrics">
          <div class="metric-cell wide">
            <span>{{ scenario.analysisMode === 'WALKING_NETWORK' ? '步行路网覆盖率（前 → 后）' : '需求代理覆盖率（前 → 后）' }}</span>
            <b class="mono">{{ formatPercent(scenario.coverageRatioBefore) }} → {{ formatPercent(scenario.coverageRatioAfter) }}</b>
          </div>
          <div class="metric-cell">
            <span>较基线提升</span>
            <b class="delta mono">{{ scenario.improvement === null ? '—' : `+${(scenario.improvement * 100).toFixed(2)} pp` }}</b>
          </div>
          <div class="metric-cell">
            <span>新增覆盖权重</span>
            <b class="mono">{{ formatNumber(scenario.newlyCoveredWeight, 2) }}</b>
          </div>
          <template v-if="scenario.analysisMode === 'WALKING_NETWORK'">
            <div class="metric-cell wide">
              <span>平均 / 最差路网出行距离（前 → 后）</span>
              <b class="mono">{{ formatNumber(Number(scenario.meanTravelBeforeMeters ?? 0), 0) }} → {{ formatNumber(Number(scenario.meanTravelAfterMeters ?? 0), 0) }} m / {{ formatNumber(Number(scenario.worstTravelBeforeMeters ?? 0), 0) }} → {{ formatNumber(Number(scenario.worstTravelAfterMeters ?? 0), 0) }} m</b>
            </div>
            <div class="metric-cell">
              <span>与现有服务重叠</span>
              <b class="mono">{{ formatPercent(Number(scenario.overlapWithExistingRatio ?? 0)) }}</b>
            </div>
          </template>
        </div>
      </article>
    </div>

    <div class="whatif-note">
      <b>口径与假设：</b>各方案在<b>同一数据快照、同一需求代理网格、同一候选集、同一服务半径与参数</b>下由 OR-Tools CP-SAT 求解；
      {{ scenarios.some((s) => s.analysisMode === 'WALKING_NETWORK') ? '本次为真实步行路网口径（分层多目标：路网覆盖 → 平均出行距离 → 最差出行距离 → 服务重叠），不是面积或真实人口覆盖率，也不是等权综合分数。' : '本次为欧氏距离显式降级模式，比较的是「新增覆盖的代理需求权重」对应的需求代理覆盖率，不是面积覆盖率，也不是真实人口覆盖率。' }}
      允许最多选择 k 个候选点（≤ k）；若某个方案状态为可行解（FEASIBLE）而非 OPTIMAL，表示在时间限制内找到可行解但未证明最优。
      What-if 是模型假设下的确定性对比，不是对未来真实结果的保证。
    </div>
  </div>
</template>

<style scoped>
.whatif {
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.whatif-baseline {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}
.wb-cell {
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #f8fafc;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.wb-cell span {
  font-size: 10px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wb-cell b {
  font-size: 13px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.scenario-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.whatif-scenario {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 9px 10px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.whatif-scenario.current {
  border-color: #93c5fd;
  background: #f7fbff;
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.07);
}
.scenario-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.scenario-title {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text);
  min-width: 0;
  flex-wrap: wrap;
}
.fac-count {
  display: inline-grid;
  place-items: center;
  min-width: 24px;
  height: 24px;
  border-radius: 7px;
  background: #e2e8f0;
  color: #0f172a;
  font-weight: 800;
  font-size: 12px;
  font-family: var(--font-mono);
}
.whatif-scenario.current .fac-count {
  background: var(--primary);
  color: #ffffff;
}
.scenario-head .badge {
  height: 19px;
  font-size: 10px;
}
.scenario-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  font-size: 10px;
  color: #64748b;
}
.scenario-selected {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  min-height: 20px;
}
.cand-pill {
  display: inline-block;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #047857;
  border-radius: 5px;
  padding: 1px 6px;
  font-size: 10.5px;
  font-weight: 700;
  white-space: nowrap;
}
.scenario-metrics {
  display: grid;
  grid-template-columns: 1.55fr 1fr 1fr;
  gap: 5px;
}
.metric-cell {
  border: 1px solid var(--border);
  border-radius: 7px;
  padding: 5px 7px;
  background: #fbfdff;
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.metric-cell span {
  font-size: 9.5px;
  color: var(--muted);
  line-height: 1.35;
}
.metric-cell b {
  font-size: 11.5px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.delta {
  color: #047857;
}
.whatif-note {
  font-size: 10.5px;
  line-height: 1.6;
  color: #475569;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 9px;
}
</style>
