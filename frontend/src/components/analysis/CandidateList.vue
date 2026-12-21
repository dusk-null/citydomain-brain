<script setup lang="ts">
import { computed } from 'vue'

import { useMapStore } from '@/stores/map'
import { useTaskStore } from '@/stores/task'

const taskStore = useTaskStore()
const mapStore = useMapStore()

const payload = computed(() => taskStore.candidates)
const items = computed(() => payload.value?.items ?? [])
const isOptimized = computed(() => payload.value?.optimizationStatus === 'OPTIMAL' || payload.value?.optimizationStatus === 'FEASIBLE')
const isNoUnmetDemand = computed(
  () =>
    payload.value?.optimizationStatus === 'NO_UNMET_DEMAND' ||
    payload.value?.selectionMethod === 'NONE_NO_UNMET_DEMAND',
)
const candidateCount = computed(() => Number(payload.value?.candidateCount ?? items.value.length))
const audit = computed(() => payload.value?.candidateAudit)
const auditRows = computed(() => {
  const value = audit.value
  if (!value) return []
  return [
    ['原始生成', value.rawCandidateCount],
    ['区域过滤后', value.afterRegionFilterCount],
    ['业务约束过滤后', value.afterConstraintFilterCount],
    ['去重后', value.afterDeduplicationCount],
    ['几何校验后', value.afterGeometryValidationCount],
    ['最终候选点', value.finalCandidateCount],
    ['MCLP 实际输入', value.mclpInputCandidateCount],
    ['MCLP 实际选中', value.mclpSelectedCount],
  ] as Array<[string, number | null]>
})
const filterRows = computed(() =>
  Object.entries(audit.value?.filterReasons ?? audit.value?.filterReasonCounts ?? {}).filter(([, count]) => Number(count) > 0),
)
const isCoverageOnly = computed(
  () =>
    payload.value?.selectionMethod === 'NONE_COVERAGE_ONLY' ||
    payload.value?.optimizationStatus === 'SKIPPED_COVERAGE_ONLY' ||
    (payload.value as { coverageOnly?: boolean } | null)?.coverageOnly === true,
)

function select(candidateId: string) {
  mapStore.selectCandidate(candidateId)
  mapStore.setLayerVisible('candidates', true)
}
</script>

<template>
  <div v-if="payload" class="candidate-list-wrap">
    <div class="sel-banner" :class="isCoverageOnly || isNoUnmetDemand ? 'sel-neutral' : isOptimized ? 'sel-ok' : 'sel-warn'">
      <template v-if="isCoverageOnly">
        <b>仅分析现状覆盖（未启用选址优化）</b>
        <div>
          本次 newFacilityCount=0：不生成候选点、不启用单点评分与 MCLP 组合优化，因此没有推荐候选。若要推荐新增药店，请把新增数量改为 1–12 家并重新确认分析。
        </div>
      </template>
      <template v-else-if="isNoUnmetDemand">
        <b>现状覆盖充分，暂不建议新增（{{ payload.optimizationStatus }}）</b>
        <div>
          业务建议新增 {{ payload.suggestedFacilityCount ?? 0 }} 家 · 请求预算 {{ payload.requestedFacilityCount ?? '—' }} 家 · 候选点池
          {{ candidateCount }} 个 · MCLP 实际选中 {{ payload.selectedCount }} 个。{{ payload.optimizationMessage }}。候选点池仅供诊断，不代表推荐选址；未伪造候选坐标。
        </div>
      </template>
      <template v-else-if="isOptimized">
        <b>选择方法：组合优化（{{ payload.selectionMethod }}）</b>
        <div>
          状态 <span class="mono">{{ payload.optimizationStatus }}</span> · 请求新增 {{ payload.requestedFacilityCount }} 家，实际选中
          {{ payload.selectedCandidateIds.length }} 个；目标值 {{ payload.optimizationSummary?.objectiveValue }}（新增覆盖代理需求权重）。
          {{ payload.optimizationSummary?.message }}
        </div>
      </template>
      <template v-else>
        <b>组合优化未得到可行解（{{ payload.optimizationStatus }}）</b>
        <div>{{ payload.optimizationMessage }} 以下列表仅为单点评分排序（{{ payload.selectionMethod }}），不代表组合最优，不应直接作为推荐方案。</div>
      </template>
    </div>

    <details v-if="audit" class="candidate-audit">
      <summary>候选点生成诊断（最终 {{ candidateCount }} 个；建议 {{ payload.suggestedFacilityCount ?? 0 }} 家）</summary>
      <div class="audit-grid">
        <span v-for="[label, value] in auditRows" :key="label">{{ label }}：<b>{{ value === null ? '未执行' : value }}</b></span>
      </div>
      <div v-if="filterRows.length" class="audit-reasons">
        过滤原因：<span v-for="[reason, count] in filterRows" :key="reason">{{ reason }}={{ count }}</span>
      </div>
      <p v-if="audit.notes" class="audit-note">{{ audit.notes }}</p>
    </details>

    <div v-if="!items.length" class="empty-state">
      <template v-if="isCoverageOnly">
        <strong>仅分析现状，未生成候选点</strong>
        <span>本次只评估现有药店的面积覆盖与需求代理基线；不提供候选点或选址建议。修改新增数量后重新分析即可获得推荐。</span>
      </template>
      <template v-else-if="isNoUnmetDemand">
        <strong>未生成候选点：现状未覆盖区面积为 0</strong>
        <span>候选点只从现状服务的未覆盖区域生成；这是无新增覆盖需求，不是候选生成失败，也未伪造候选坐标。</span>
      </template>
      <template v-else>
        <strong>没有满足硬约束的候选点</strong>
        <span>区域可能已被现有服务完全覆盖，或未覆盖区被水体/最小间距等约束排除。组合优化状态：{{ payload.optimizationStatus }}。</span>
      </template>
    </div>

    <div v-else class="candidate-list scroll-thin">
      <button
        v-for="item in items"
        :key="item.candidateId"
        type="button"
        class="candidate-row"
        :class="{ selected: item.candidateId === mapStore.selectedCandidateId, picked: item.selectedByOptimization }"
        @click="select(item.candidateId)"
      >
        <span class="rank-box" :class="{ picked: item.selectedByOptimization }">{{ item.rank }}</span>
        <span class="row-main">
          <span class="row-top">
            <span class="cand-id mono">{{ item.candidateId }}</span>
        <span v-if="item.selectedByOptimization" class="badge badge-green">★ 组合优化选中 #{{ item.optimizationRank }}</span>
            <span v-else-if="isOptimized" class="badge badge-gray">未入选</span>
            <span v-else class="badge badge-amber">仅单点评分</span>
          </span>
          <span class="score-row">
            <span class="score-bar"><i :style="{ width: `${Math.max(2, item.score * 100)}%` }"></i></span>
            <span class="score-num">{{ item.score.toFixed(4) }}</span>
          </span>
          <span class="row-sub">新增代理需求权重 {{ item.estimatedNewDemandWeight.toFixed(2) }} · {{ item.reasons[0] }}</span>
        </span>
      </button>
    </div>
    <p v-if="!isCoverageOnly" class="list-note">
        单点评分与组合优化是两套口径：左上角序号为单点评分名次；绿色「组合优化选中」才来自 CP-SAT 路网多目标/降级 MCLP。<b>未入选不代表位置差，入选也不代表可建设。</b>
    </p>
  </div>
  <div v-else class="empty-state"><span class="spinner"></span> 正在加载候选点…</div>
</template>

<style scoped>
.candidate-list-wrap {
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.sel-banner {
  border-radius: 9px;
  padding: 8px 10px;
  font-size: 11.5px;
  line-height: 1.55;
  border: 1px solid transparent;
}
.sel-banner b {
  display: block;
  margin-bottom: 2px;
  font-size: 12px;
}
.sel-ok {
  background: var(--accent-soft);
  border-color: #a7f3d0;
  color: #065f46;
}
.sel-warn {
  background: var(--warning-soft);
  border-color: #fde68a;
  color: #78350f;
}
.sel-neutral {
  background: #eff6ff;
  border-color: #bfdbfe;
  color: #1d4ed8;
}
.candidate-audit {
  border: 1px solid var(--border);
  background: var(--panel-soft);
  padding: 6px 8px;
  font-size: 10px;
  line-height: 1.55;
  color: var(--text-2);
}
.candidate-audit summary { cursor: pointer; color: var(--text-2); font-weight: 600; }
.audit-grid { display: flex; flex-wrap: wrap; gap: 2px 10px; margin-top: 5px; }
.audit-grid b { color: var(--text); font-variant-numeric: tabular-nums; }
.audit-reasons { display: flex; flex-wrap: wrap; gap: 2px 8px; margin-top: 4px; color: var(--muted); }
.audit-note { margin: 4px 0 0; color: var(--muted); }
.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 258px;
  overflow-y: auto;
  padding-right: 2px;
}
.candidate-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  text-align: left;
  border: 1px solid var(--border);
  background: #ffffff;
  border-radius: 9px;
  padding: 7px 8px;
  transition:
    border-color 0.15s ease,
    background 0.15s ease;
}
.candidate-row:hover {
  border-color: #93c5fd;
  background: #f8fbff;
}
.candidate-row.picked {
  border-color: #a7f3d0;
  background: #f7fefb;
}
.candidate-row.selected {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.12);
}
.rank-box {
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  border-radius: 7px;
  background: #f1f5f9;
  color: #475569;
  display: grid;
  place-items: center;
  font-size: 11.5px;
  font-weight: 800;
  font-family: var(--font-mono);
}
.rank-box.picked {
  background: #059669;
  color: #ffffff;
}
.row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.row-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.cand-id {
  font-weight: 700;
  font-size: 12px;
  color: var(--text);
}
.row-top .badge {
  height: 18px;
  font-size: 9.5px;
  padding: 0 6px;
}
.score-row {
  display: flex;
  align-items: center;
  gap: 7px;
}
.score-bar {
  flex: 1;
  height: 5px;
  background: #eef2f7;
  border-radius: 99px;
  overflow: hidden;
}
.score-bar i {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: linear-gradient(90deg, #fbbf24, #f59e0b);
}
.candidate-row.picked .score-bar i {
  background: linear-gradient(90deg, #34d399, #059669);
}
.score-num {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
  color: var(--text-2);
  width: 44px;
  text-align: right;
  flex: none;
}
.row-sub {
  font-size: 10.5px;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.list-note {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.55;
  color: #64748b;
}
</style>
