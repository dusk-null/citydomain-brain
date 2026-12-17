<script setup lang="ts">
import { computed } from 'vue'

import type { AnalysisResult } from '@/api/types'
import { formatAreaSquareMeters, formatNumber, formatPercent, SOURCE_COLOR, SOURCE_TEXT } from '@/utils/format'

const props = defineProps<{ result: AnalysisResult }>()

const coverage = computed(() => props.result.metrics.coverage)
const demand = computed(() => props.result.metrics.demandProxy)
const optimization = computed(() => props.result.optimization)
const isCoverageOnly = computed(
  () =>
    props.result.optimization?.status === 'SKIPPED_COVERAGE_ONLY' ||
    props.result.optimization?.selectionMethod === 'NONE_COVERAGE_ONLY' ||
    props.result.parameters.newFacilityCount?.effectiveValue === 0,
)
const selectedCount = computed(() => props.result.selectedCandidateIds?.length ?? 0)
const k = computed(() => Number(props.result.parameters.newFacilityCount?.effectiveValue ?? optimization.value.k ?? 0))
const afterRatio = computed(() => {
  if (!optimization.value.hasSolution) return null
  if (demand.value.totalDemandWeight <= 0) return null
  return Math.min(1, (demand.value.baselineCoveredWeight + optimization.value.objectiveValue) / demand.value.totalDemandWeight)
})
const improvementPoints = computed(() => {
  if (afterRatio.value === null) return null
  return (afterRatio.value - demand.value.baselineCoverageRatio) * 100
})
const modeBanner = computed(() => {
  const fallback = props.result.dataMode.fallback
  if (fallback?.fallbackApplied) {
    return {
      kind: 'amber',
      title: 'AUTO 已降级为 MOCK（已全链路披露）',
      text: `请求模式 AUTO，真实数据获取失败：${fallback.reason}。当前生效数据模式 MOCK，所有空间数据为模拟生成，仅用于演示。`,
    }
  }
  if (props.result.dataMode.effectiveDataMode === 'MOCK') {
    return {
      kind: 'orange',
      title: '模拟数据 MOCK · 仅供功能演示',
      text: '本次空间数据由程序生成，不代表任何真实药店、道路、水系、住宅或人口分布，不得用于现实决策。',
    }
  }
  return {
    kind: 'green',
    title: '真实数据 REAL',
    text: `请求与生效数据模式均为 REAL；真实数据获取失败时任务会明确失败，不会静默改用模拟数据。`,
  }
})
const scoreLabel = computed(() =>
  isCoverageOnly.value ? '仅分析现状，未启用选址优化' : optimization.value.hasSolution ? '选中候选点' : '未得到可行解',
)
</script>

<template>
  <div class="metric-summary">
    <div class="mode-banner" :class="`mode-${modeBanner.kind}`">
      <div class="mode-title">{{ modeBanner.title }}</div>
      <div class="mode-text">{{ modeBanner.text }}</div>
    </div>

    <div class="metric-grid">
      <div class="metric-card">
        <div class="metric-label">现状面积覆盖率</div>
        <div class="metric-value">{{ formatPercent(coverage.areaCoverageRatio) }}</div>
        <div class="metric-sub">
          覆盖 {{ formatAreaSquareMeters(coverage.coveredAreaSquareMeters) }} / 区域 {{ formatAreaSquareMeters(coverage.regionAreaSquareMeters) }}
        </div>
      </div>
      <div class="metric-card metric-orange">
        <div class="metric-label">未覆盖薄弱面积</div>
        <div class="metric-value">{{ formatAreaSquareMeters(coverage.uncoveredAreaSquareMeters) }}</div>
        <div class="metric-sub">服务半径 {{ formatNumber(coverage.thresholdMeters, 0) }} m · 欧氏距离</div>
      </div>
      <div class="metric-card">
        <div class="metric-label">现有药店 POI</div>
        <div class="metric-value">{{ coverage.facilityCount }} <small>家</small></div>
        <div class="metric-sub">{{ result.dataMode.effectiveDataMode === 'MOCK' ? '模拟点位' : '高德 POI，已过滤到区域' }}</div>
      </div>
      <div class="metric-card metric-purple">
        <div class="metric-label">需求代理基线覆盖率</div>
        <div class="metric-value">{{ formatPercent(demand.baselineCoverageRatio) }}</div>
        <div class="metric-sub">代理估计，非真实人口口径</div>
      </div>
      <div class="metric-card" :class="isCoverageOnly ? 'metric-blue' : optimization.hasSolution ? 'metric-green' : 'metric-red'">
        <div class="metric-label">{{ isCoverageOnly ? '选址优化' : 'MCLP 组合优化推荐' }}</div>
        <template v-if="isCoverageOnly">
          <div class="metric-value"><small>未启用</small></div>
          <div class="metric-sub">仅分析现状（newFacilityCount=0），未生成候选点、未运行组合优化</div>
        </template>
        <template v-else>
          <div class="metric-value">
            {{ selectedCount }} <small>/ {{ k }} 家</small>
          </div>
          <div class="metric-sub">{{ scoreLabel }} · 状态 {{ optimization.status }}</div>
        </template>
      </div>
      <div class="metric-card metric-green">
        <div class="metric-label">新增后需求代理覆盖率（模型）</div>
        <div class="metric-value">{{ afterRatio === null ? '—' : formatPercent(afterRatio) }}</div>
        <div class="metric-sub">
          <template v-if="isCoverageOnly">仅分析现状，未生成新增设施情景</template>
          <template v-else-if="improvementPoints !== null">较基线 {{ improvementPoints >= 0 ? '+' : '' }}{{ improvementPoints.toFixed(1) }} 个百分点（假设情景）</template>
          <template v-else>组合优化未得到可行解，不能推算提升</template>
        </div>
      </div>
    </div>

    <div class="caliber-line">
      <b>指标口径：</b>面积覆盖率 = 覆盖区面积 ÷ 分析区域面积（{{ coverage.denominator }}）。{{ coverage.method }}。
      需求代理覆盖率使用{{ demand.basisLabel }}；两类覆盖率分母不同，不得混用。
    </div>

    <div class="param-strip">
      <div v-for="(param, name) in result.parameters" :key="name" class="param-item">
        <div class="param-name">{{ name === 'newFacilityCount' ? '建议新增数量' : name === 'serviceThresholdMeters' ? '服务半径' : name }}</div>
        <div class="param-value">
          {{ param.effectiveValue ?? '—' }}
          <span class="param-unit">{{ name === 'newFacilityCount' ? '家' : name === 'serviceThresholdMeters' ? '米' : '' }}</span>
        </div>
        <span class="source-chip" :style="{ '--chip-color': SOURCE_COLOR[param.source] }">{{ SOURCE_TEXT[param.source] ?? param.source }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.metric-summary {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mode-banner {
  border-radius: 10px;
  padding: 9px 11px;
  border: 1px solid transparent;
}
.mode-title {
  font-size: 12px;
  font-weight: 700;
}
.mode-text {
  margin-top: 2px;
  font-size: 11.5px;
  line-height: 1.55;
}
.mode-orange {
  background: #fff7ed;
  border-color: #fdba74;
  color: #9a3412;
}
.mode-amber {
  background: #fffbeb;
  border-color: #fcd34d;
  color: #92400e;
}
.mode-green {
  background: #f0fdf4;
  border-color: #bbf7d0;
  color: #166534;
}
.metric-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.metric-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 9px 10px;
  background: #fbfdff;
  border-left: 3px solid #93c5fd;
  min-width: 0;
}
.metric-orange {
  border-left-color: #fb923c;
  background: #fffbf7;
}
.metric-purple {
  border-left-color: #a78bfa;
  background: #fbfaff;
}
.metric-blue {
  border-left-color: #60a5fa;
  background: #f8fbff;
}
.metric-green {
  border-left-color: #34d399;
  background: #f7fefb;
}
.metric-red {
  border-left-color: #f87171;
  background: #fff9f9;
}
.metric-label {
  font-size: 11px;
  font-weight: 600;
  color: #64748b;
  line-height: 1.4;
}
.metric-value {
  font-size: 21px;
  font-weight: 800;
  letter-spacing: -0.02em;
  color: #0f172a;
  line-height: 1.28;
  margin-top: 2px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.metric-value small {
  font-size: 11px;
  font-weight: 600;
  color: #64748b;
  letter-spacing: 0;
}
.metric-sub {
  font-size: 10.5px;
  color: #64748b;
  line-height: 1.45;
  margin-top: 2px;
  word-break: break-word;
}
.caliber-line {
  font-size: 11px;
  line-height: 1.6;
  color: #475569;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 9px;
}
.param-strip {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.param-item {
  flex: 1 1 120px;
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 7px 9px;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.param-name {
  font-size: 10.5px;
  color: var(--muted);
  font-weight: 600;
}
.param-value {
  font-size: 15px;
  font-weight: 700;
  color: var(--text);
  line-height: 1.3;
}
.param-unit {
  font-size: 10.5px;
  font-weight: 500;
  color: var(--muted);
}
.source-chip {
  align-self: flex-start;
  margin-top: 1px;
}
</style>
