<script setup lang="ts">
import { computed } from 'vue'

import type { AnalysisResult } from '@/api/types'
import { formatAreaSquareMeters, formatNumber, formatPercent, SOURCE_COLOR, SOURCE_TEXT } from '@/utils/format'

const props = defineProps<{ result: AnalysisResult }>()

const coverage = computed(() => props.result.metrics.coverage)
const demand = computed(() => props.result.metrics.demandProxy)
const optimization = computed(() => props.result.optimization)
const walking = computed(() => props.result.metrics.walkingAccessibility)
const walkingMode = computed(() => optimization.value?.analysisMode === 'WALKING_NETWORK' && Boolean(walking.value?.available))
const isCoverageOnly = computed(
  () =>
    optimization.value?.status === 'SKIPPED_COVERAGE_ONLY' ||
    optimization.value?.selectionMethod === 'NONE_COVERAGE_ONLY' ||
    props.result.parameters.newFacilityCount?.effectiveValue === 0,
)
const isNoUnmetDemand = computed(
  () =>
    optimization.value?.status === 'NO_UNMET_DEMAND' ||
    optimization.value?.selectionMethod === 'NONE_NO_UNMET_DEMAND',
)
const k = computed(() => Number(props.result.parameters.newFacilityCount?.effectiveValue ?? optimization.value.k ?? 0))
const suggestedCount = computed(() => Number(props.result.suggestedFacilityCount ?? k.value ?? 0))
const suggestedRationale = computed(() => props.result.suggestedFacilityCountRationale || '面积配额值只是粗略初始估算，不等于已验证的建设需求')
const candidateCount = computed(() => Number(props.result.candidateCount ?? 0))
const selectedCount = computed(() => Number(props.result.selectedFacilityCount ?? props.result.selectedCandidateIds?.length ?? 0))
const afterRatio = computed(() => {
  if (walkingMode.value && walking.value?.selectedEvaluation?.afterCoverageRatio !== undefined) {
    return Number(walking.value.selectedEvaluation.afterCoverageRatio)
  }
  if (isNoUnmetDemand.value) return demand.value.baselineCoverageRatio
  if (!optimization.value.hasSolution) return null
  if (demand.value.totalDemandWeight <= 0) return null
  return Math.min(1, (demand.value.baselineCoveredWeight + optimization.value.objectiveValue) / demand.value.totalDemandWeight)
})
const improvementPoints = computed(() => {
  if (afterRatio.value === null) return null
  return (afterRatio.value - demand.value.baselineCoverageRatio) * 100
})
const isMock = computed(() => props.result.dataMode.effectiveDataMode === 'MOCK')
const scoreLabel = computed(() =>
  isCoverageOnly.value
    ? '仅分析现状，未启用选址优化'
    : isNoUnmetDemand.value
      ? '无未满足新增需求'
      : optimization.value.hasSolution
        ? '选中候选点'
        : '未得到可行解',
)
</script>

<template>
  <div class="metric-summary">
    <div class="mode-banner" :class="isMock ? 'mode-mock' : 'mode-real'">
      <span class="mode-stamp">{{ isMock ? 'MOCK / 模拟数据' : 'REAL / 真实数据' }}</span>
      <span class="mode-text">
        {{ isMock
          ? '本次空间数据由程序生成，不代表真实药店、道路、水系、住宅或人口分布，仅用于功能演示。'
          : '请求与生效模式均为 REAL；真实数据获取失败会明确失败，不静默切换模拟数据。' }}
      </span>
    </div>

    <div class="summary-ledger">
      <div class="ledger-row">
        <div class="ledger-label">现状面积覆盖率 <small>欧氏缓冲区</small></div>
        <div class="ledger-value">{{ formatPercent(coverage.areaCoverageRatio) }}</div>
        <div class="ledger-note">覆盖 {{ formatAreaSquareMeters(coverage.coveredAreaSquareMeters) }} / 区域 {{ formatAreaSquareMeters(coverage.regionAreaSquareMeters) }}</div>
      </div>
      <div class="ledger-row">
        <div class="ledger-label">未覆盖薄弱面积</div>
        <div class="ledger-value">{{ formatAreaSquareMeters(coverage.uncoveredAreaSquareMeters) }}</div>
        <div class="ledger-note">服务半径 {{ formatNumber(coverage.thresholdMeters, 0) }} m · 欧氏距离，不是步行可达范围</div>
      </div>
      <div class="ledger-row">
        <div class="ledger-label">现有药店 POI</div>
        <div class="ledger-value">{{ coverage.facilityCount }} <small>家</small></div>
        <div class="ledger-note">{{ isMock ? '模拟点位' : '高德 POI，已转换坐标并过滤到区域' }}</div>
      </div>
      <div class="ledger-row">
        <div class="ledger-label">需求代理基线覆盖率</div>
        <div class="ledger-value">{{ formatPercent(demand.baselineCoverageRatio) }}</div>
        <div class="ledger-note">代理估计，非真实人口口径</div>
      </div>
      <template v-if="walkingMode">
        <div class="ledger-row">
          <div class="ledger-label">真实步行路网基线覆盖率 <small>路网最短路</small></div>
          <div class="ledger-value">{{ formatPercent(Number(walking?.baselineNetworkCoverageRatio ?? 0)) }}</div>
          <div class="ledger-note">需求代理权重 · 阈值 {{ formatNumber(Number(walking?.thresholdMeters ?? 0), 0) }} m · 吸附 {{ walking?.demandSnap?.snappedCount ?? '—' }}/{{ walking?.demandSnap?.count ?? '—' }}</div>
        </div>
        <div class="ledger-row">
          <div class="ledger-label">路网基准出行距离</div>
          <div class="ledger-value">{{ formatNumber(Number(walking?.baselineTravel?.meanMeters ?? 0), 0) }} <small>m 均值</small></div>
          <div class="ledger-note">最差 {{ formatNumber(Number(walking?.baselineTravel?.worstMeters ?? 0), 0) }} m · 路网阻抗估算 {{ walking?.baselineTravel?.worstMinutes ?? '—' }} 分钟（含过街等待/坡度标签或 DEM 折算，可选车行路况代理），不是实时导航</div>
        </div>
      </template>
      <div class="ledger-row">
        <div class="ledger-label">建议新增数量 <small>业务建议</small></div>
        <div class="ledger-value">{{ suggestedCount }} <small>家</small></div>
        <div class="ledger-note">{{ suggestedRationale }}</div>
      </div>
      <div class="ledger-row">
        <div class="ledger-label">实际候选点</div>
        <div class="ledger-value">{{ candidateCount }} <small>个</small></div>
        <div class="ledger-note">由未覆盖区和硬约束真实生成的候选位置数；不是按建议数量构造</div>
      </div>
      <div class="ledger-row" :class="isCoverageOnly ? '' : optimization.hasSolution ? 'row-accent' : isNoUnmetDemand ? '' : 'row-warn'">
        <div class="ledger-label">{{ isCoverageOnly ? '选址优化' : walkingMode ? '步行路网多目标推荐' : 'MCLP 组合优化推荐（欧氏降级）' }}</div>
        <template v-if="isCoverageOnly">
          <div class="ledger-value"><small>未启用</small></div>
          <div class="ledger-note">仅分析现状（newFacilityCount=0），未生成候选点、未运行组合优化</div>
        </template>
        <template v-else-if="isNoUnmetDemand">
          <div class="ledger-value">0 <small>/ {{ k }} 家</small></div>
          <div class="ledger-note">现状覆盖充分，无新增覆盖需求；未运行新增选址推荐 · 状态 {{ optimization.status }}</div>
        </template>
        <template v-else>
          <div class="ledger-value">{{ selectedCount }} <small>/ {{ k }} 家</small></div>
          <div class="ledger-note">{{ scoreLabel }} · 求解状态 {{ optimization.status }}</div>
        </template>
      </div>
      <div class="ledger-row">
        <div class="ledger-label">新增后需求代理覆盖率（模型）</div>
        <div class="ledger-value">{{ afterRatio === null ? '—' : formatPercent(afterRatio) }}</div>
        <div class="ledger-note">
          <template v-if="isCoverageOnly">仅分析现状，未生成新增设施情景</template>
          <template v-else-if="isNoUnmetDemand">无新增需求，覆盖率保持现状</template>
          <template v-else-if="walkingMode">较路网基线 {{ (Number(walking?.selectedEvaluation?.coverageImprovement ?? 0) * 100).toFixed(1) }} 个百分点（需求代理权重模型）</template>
          <template v-else-if="improvementPoints !== null">较基线 {{ improvementPoints >= 0 ? '+' : '' }}{{ improvementPoints.toFixed(1) }} 个百分点（假设情景）</template>
          <template v-else>组合优化未得到可行解，不能推算提升</template>
        </div>
      </div>
    </div>

    <div class="caliber-line">
      <b>指标口径</b>
      面积覆盖率 = 覆盖区面积 ÷ 分析区域面积（{{ coverage.denominator }}）。{{ coverage.method }}。
      需求代理覆盖率使用{{ demand.basisLabel }}；两类覆盖率分母不同，不得混用。
    </div>

    <div class="param-strip">
      <div v-for="(param, name) in result.parameters" :key="name" class="param-item">
        <div class="param-name">{{ name === 'newFacilityCount' ? '新增数量参数（请求/自动）' : name === 'serviceThresholdMeters' ? '服务半径' : name }}</div>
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
.metric-summary { display: flex; flex-direction: column; gap: 12px; }
.mode-banner { display: flex; align-items: flex-start; gap: 9px; padding: 8px 9px; border: 1px solid var(--border); border-left: 3px solid var(--accent); background: var(--panel-soft); }
.mode-banner.mode-mock { border-left-color: var(--orange); background: var(--orange-soft); }
.mode-stamp { flex: none; font-family: var(--font-mono); font-size: 8.5px; font-weight: 600; letter-spacing: 0.05em; padding-top: 1px; color: var(--accent); }
.mode-mock .mode-stamp { color: var(--orange); }
.mode-text { font-size: 10px; line-height: 1.55; color: var(--text-2); }
.summary-ledger { border-top: 1px solid var(--border); }
.ledger-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 2px 10px; align-items: baseline; padding: 9px 1px 8px; border-bottom: 1px solid var(--border); }
.ledger-label { font-size: 11px; font-weight: 600; color: var(--text-2); }
.ledger-label small { font-size: 9px; font-weight: 400; color: var(--muted); margin-left: 4px; }
.ledger-value { grid-column: 2; grid-row: 1; font-size: 21px; font-weight: 650; letter-spacing: -0.025em; color: var(--text); font-variant-numeric: tabular-nums; white-space: nowrap; line-height: 1.1; }
.ledger-value small { font-size: 10px; font-weight: 500; color: var(--muted); letter-spacing: 0; }
.ledger-note { grid-column: 1 / -1; font-size: 10px; line-height: 1.5; color: var(--muted); padding-right: 2px; }
.row-accent .ledger-value { color: var(--primary); }
.row-warn .ledger-value { color: var(--warning); }
.caliber-line { font-size: 10px; line-height: 1.65; color: var(--text-2); background: var(--panel-soft); border: 1px solid var(--border); padding: 7px 8px; }
.caliber-line b { display: block; margin-bottom: 2px; font-size: 9px; letter-spacing: 0.06em; color: var(--muted); }
.param-strip { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0; border-top: 1px solid var(--border); border-bottom: 1px solid var(--border); }
.param-item { padding: 7px 7px 8px 1px; display: flex; flex-direction: column; gap: 1px; min-width: 0; border-right: 1px solid var(--border); }
.param-item:nth-child(2n) { border-right: 0; padding-left: 9px; }
.param-name { font-size: 9px; color: var(--muted); letter-spacing: 0.02em; }
.param-value { font-size: 15px; font-weight: 600; color: var(--text); line-height: 1.3; font-variant-numeric: tabular-nums; }
.param-unit { font-size: 10px; font-weight: 400; color: var(--muted); }
.source-chip { align-self: flex-start; margin-top: 2px; }
</style>
