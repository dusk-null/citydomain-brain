<script setup lang="ts">
import { computed } from 'vue'

import type { CandidateItem } from '@/api/types'
import { useMapStore } from '@/stores/map'
import { useTaskStore } from '@/stores/task'
import { formatCoordinate, formatNumber } from '@/utils/format'

const taskStore = useTaskStore()
const mapStore = useMapStore()

const selected = computed<CandidateItem | null>(() => {
  const id = mapStore.selectedCandidateId
  if (!id) return null
  return taskStore.candidates?.items.find((item) => item.candidateId === id) ?? null
})

const DIM_LABELS: Record<string, { label: string; hint: string }> = {
  demandDensity: { label: '需求密度', hint: '服务半径内代理需求权重（含已被覆盖的需求）' },
  coverageGap: { label: '覆盖缺口', hint: '候选点到最近既有药店的欧氏距离，越远缺口越大（0–1）' },
  roadAccessibility: { label: '道路邻近度（欧氏）', hint: '到最近道路几何的欧氏距离指数衰减得分（0–1），不是步行路网距离' },
}

const walking = computed(() => taskStore.result?.metrics?.walkingAccessibility)
const walkingSummary = computed(() => {
  const idx = selected.value?.candidateIndex
  if (idx === undefined) return null
  return (walking.value?.candidateSummaries ?? []).find((item: Record<string, any>) => Number(item.candidateIndex) === Number(idx)) ?? null
})
const recommendation = computed<Record<string, any> | null>(() => selected.value?.recommendationMetrics ?? null)

function scoreColor(score: number): string {
  if (score >= 0.75) return '#059669'
  if (score >= 0.5) return '#2563eb'
  return '#d97706'
}

function clearSelection() {
  mapStore.selectCandidate(null)
}
</script>

<template>
  <div v-if="selected" class="candidate-detail card">
    <header class="cd-head">
      <div>
        <div class="cd-title-row">
          <span class="cd-title mono">{{ selected.candidateId }}</span>
          <span v-if="selected.selectedByOptimization" class="badge badge-green">★ 组合优化选中 · 标记 #{{ selected.optimizationRank }}</span>
          <span v-else class="badge badge-amber">单点评分第 {{ selected.rank }} 名 · 未入选</span>
        </div>
        <div class="cd-coord mono">WGS84 {{ formatCoordinate(selected.longitude, selected.latitude) }}</div>
      </div>
      <button class="link-btn small" type="button" @click="clearSelection">关闭</button>
    </header>

    <div class="cd-score-row">
      <div class="cd-score" :style="{ color: scoreColor(selected.score) }">{{ selected.score.toFixed(4) }}</div>
      <div class="cd-score-meta">
        <div class="small strong">单点评分（加权和，0–1）</div>
        <div class="small muted">由行业配置权重与可用维度计算；单点评分第 {{ selected.rank }} 名，不代表组合最优。</div>
      </div>
    </div>

    <div class="cd-grid">
      <div class="cd-kv"><span>若单独新增，可覆盖代理需求权重</span><b>{{ formatNumber(selected.estimatedNewDemandWeight) }}</b></div>
      <div class="cd-kv"><span>可新增覆盖的代理需求网格点</span><b>{{ selected.estimatedNewDemandPoints }} 个</b></div>
      <div class="cd-kv"><span>距最近既有药店</span><b>{{ selected.nearestExistingDistanceMeters === null ? '—' : `${formatNumber(selected.nearestExistingDistanceMeters, 0)} m` }}</b></div>
      <div class="cd-kv"><span>距最近道路（欧氏）</span><b>{{ selected.roadDistanceMeters === null ? '不可用' : `${formatNumber(selected.roadDistanceMeters, 0)} m` }}</b></div>
      <div class="cd-kv"><span>候选点生成来源</span><b>{{ selected.generationSource === 'ROAD_NETWORK_EDGE_SAMPLE' ? '真实步行道路边采样' : selected.generationSource ?? '未记录' }}</b></div>
      <div class="cd-kv"><span>潜在空间位置性质</span><b>潜在候选位置 · 非可建设地块</b></div>
    </div>

    <section v-if="walkingSummary" class="cd-section">
      <h4>真实步行路网与多目标优化依据</h4>
      <div class="cd-grid">
        <div class="cd-kv"><span>可吸附到步行路网</span><b>{{ walkingSummary.snapped ? `是（${formatNumber(walkingSummary.snapDistanceMeters, 1)} m）` : `否：${walkingSummary.snapReason ?? '不可用'}` }}</b></div>
        <div class="cd-kv"><span>到最近既有药店的路网距离</span><b>{{ walkingSummary.nearestExistingRoadDistanceMeters === null ? '—（跨分量/不可达）' : `${formatNumber(walkingSummary.nearestExistingRoadDistanceMeters, 0)} m` }}</b></div>
        <div class="cd-kv"><span>单独新增的路网覆盖代理权重</span><b>{{ formatNumber(walkingSummary.coverageGainWeight) }}</b></div>
        <div class="cd-kv"><span>单独新增覆盖的需求点数</span><b>{{ walkingSummary.newlyCoveredDemandCount }} 个</b></div>
        <div class="cd-kv"><span>与既有服务覆盖重叠权重</span><b>{{ formatNumber(walkingSummary.overlapWithBaselineWeight) }}</b></div>
        <div class="cd-kv"><span>是否被组合优化选中</span><b>{{ selected.selectedByOptimization ? `是 · 第 ${selected.optimizationRank} 位` : '否' }}</b></div>
      </div>
      <template v-if="recommendation">
        <p class="cd-hint">
          <strong>组合层边际贡献：</strong>在其它推荐点也选中的情况下，本点仍新覆盖代理需求权重
          {{ formatNumber(Number(recommendation.marginalCoveredWeightGivenOtherSelected ?? 0)) }}（{{ recommendation.marginalNewDemandCountGivenOtherSelected ?? 0 }} 个需求点）；
          作为最近设施服务 {{ recommendation.nearestAssignedDemandIndices?.length ?? 0 }} 个需求点，权重 {{ formatNumber(Number(recommendation.nearestAssignedWeight ?? 0)) }}。
        </p>
        <p v-if="(recommendation.otherSelected ?? []).length" class="cd-hint">
          <strong>与其他推荐点：</strong>
          <span v-for="(other, idx) in recommendation.otherSelected" :key="idx">
            {{ other.otherCandidateIndex }}：路网距离 {{ other.roadDistanceMeters === null ? '跨分量/不可达（未伪造）' : `${formatNumber(other.roadDistanceMeters, 0)} m` }}，需求覆盖 Jaccard 重叠 {{ other.demandCoverageJaccard ?? '—' }}；
          </span>
        </p>
        <p class="cd-hint">路网距离为 OSM 步行道路图边吸附后的阻抗最短路 + 两端吸附连接距离；阻抗含过街等待/台阶/路面/坡度（OSM incline 标签或 DEM 高程）折算，启用时叠加高德车行路况代理系数（非实时步行人流），按基准步速 1.25 m/s 估算时间，不是实时导航。组合目标按路网覆盖 → 加权平均距离 → 最差距离 → 服务重叠分层优化，不按固定距离阈值人为分散。</p>
      </template>
      <p class="cd-hint">“单独新增”覆盖是单点上限，不代表组合净增；组合真实边际与重叠见上。需求为代理估计，候选不是可建设用地，推荐必须实地踏勘。</p>
    </section>

    <section class="cd-section">
      <h4>评分分项与权重</h4>
      <table class="data-table score-table">
        <thead>
          <tr>
            <th>维度</th>
            <th>原始值</th>
            <th>归一化</th>
            <th>原始权重</th>
            <th>实际权重</th>
            <th>加权贡献</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(comp, dim) in selected.scoreBreakdown" :key="dim" :class="{ unavailable: !comp.available }">
            <td>
              <div class="strong">{{ DIM_LABELS[dim]?.label ?? dim }}</div>
              <div class="small muted">{{ DIM_LABELS[dim]?.hint ?? comp.unit }}</div>
            </td>
            <td class="mono">{{ comp.raw === null ? '—' : formatNumber(comp.raw, 3) }}</td>
            <td class="mono">{{ comp.available && comp.normalized !== null ? formatNumber(comp.normalized, 3) : '不可用' }}</td>
            <td class="mono">{{ comp.weightOriginal }}</td>
            <td class="mono">{{ comp.available ? comp.weightApplied : 0 }}</td>
            <td class="mono strong">{{ comp.available ? formatNumber(comp.weighted, 4) : '—' }}</td>
          </tr>
        </tbody>
      </table>
      <p class="cd-hint">缺失维度会标记为不可用，只对有效维度重新归一化权重；不会把缺失值默认当作 0 而不披露。</p>
    </section>

    <section class="cd-section">
      <h4>推荐理由（结构化证据）</h4>
      <ul class="reason-list">
        <li v-for="(reason, idx) in selected.reasons" :key="idx">{{ reason }}</li>
      </ul>
    </section>

    <section class="cd-section">
      <h4>限制与待核查事项</h4>
      <ul class="limit-list">
        <li v-for="(limit, idx) in selected.limitations" :key="idx">{{ limit }}</li>
      </ul>
    </section>
  </div>
  <div v-else class="candidate-detail placeholder">
    <strong>选择一个候选点查看详情</strong>
    <p>点击上方候选点列表，或直接点击地图上的候选点标记（绿色为 MCLP 选中，橙色为未入选），这里会展示评分分项、权重、理由、限制与坐标口径。</p>
  </div>
</template>

<style scoped>
.candidate-detail {
  padding: 11px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.candidate-detail.placeholder {
  border-style: dashed;
  border-color: var(--border-strong);
  background: #fbfdff;
  box-shadow: none;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
}
.placeholder strong {
  color: var(--text-2);
  font-size: 12.5px;
}
.placeholder p {
  margin: 0;
}
.cd-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}
.cd-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.cd-title {
  font-size: 14px;
  font-weight: 800;
  color: var(--text);
}
.cd-coord {
  margin-top: 3px;
  color: var(--muted);
  font-size: 11px;
}
.cd-score-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  background: #f8fafc;
  border-radius: 9px;
  border: 1px solid var(--border);
}
.cd-score {
  font-size: 28px;
  font-weight: 800;
  line-height: 1;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
}
.cd-score-meta {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.cd-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}
.cd-kv {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 8px;
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  background: #fff;
}
.cd-kv span {
  font-size: 10px;
  color: var(--muted);
  line-height: 1.4;
}
.cd-kv b {
  font-size: 12px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}
.cd-section h4 {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-2);
  margin: 0 0 5px;
}
.score-table {
  table-layout: auto;
}
.score-table th,
.score-table td {
  padding: 4px 4px;
}
.score-table td .small {
  line-height: 1.4;
  font-size: 10px;
}
.score-table tr.unavailable td {
  background: #fafafa;
  color: #94a3b8;
}
.cd-hint {
  margin: 5px 0 0;
  font-size: 10.5px;
  color: var(--muted);
  line-height: 1.5;
}
.reason-list,
.limit-list {
  margin: 0;
  padding-left: 17px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-2);
}
.reason-list li::marker {
  color: #059669;
}
.limit-list li::marker {
  color: #d97706;
}
</style>
