<script setup lang="ts">
import { computed } from 'vue'

import { useStartAnalysis } from '@/composables/useStartAnalysis'
import { useAgentStore } from '@/stores/agent'
import { useTaskStore } from '@/stores/task'
import { formatAreaSquareMeters, regionTypeText } from '@/utils/format'

const agent = useAgentStore()
const taskStore = useTaskStore()
const { start } = useStartAnalysis()

const region = computed(() => agent.draft?.regionResolved ?? null)
const displayName = computed(() => {
  const item = region.value
  if (!item) return ''
  const raw = item.name || item.formattedAddress || '当前分析区域'
  return item.regionType === 'ADMINISTRATIVE' && item.city && !raw.startsWith(item.city) ? `${item.city}${raw}` : raw
})
const providerAddress = computed(() => {
  const item = region.value
  if (!item) return ''
  const formatted = String(item.formattedAddress || '')
  return formatted && formatted !== displayName.value ? formatted : ''
})
const sourceLabel = computed(() => {
  const item = region.value
  if (!item) return ''
  if (item.locationSource === 'MAP_POI') return '用户明确选定的地图地点（源 WGS84）'
  if (item.locationSource === 'ADDRESS') return '用户提供的地址（源 WGS84）'
  if (item.locationSource === 'BROWSER_GPS') return '浏览器定位（源 WGS84）'
  if (item.sourceProvider === 'USER') return `用户绘制/选择（源 ${item.sourceCoordinateSystem}）`
  if (item.sourceProvider === 'USER_LOCATION') return `浏览器定位（源 ${item.sourceCoordinateSystem}）`
  return `高德地图（源 ${item.sourceCoordinateSystem}）`
})
const centerSourceLabel = computed(() => {
  const source = region.value?.locationSource
  if (source === 'MAP_POI') return '用户明确选定的地图地点'
  if (source === 'ADDRESS') return '用户提供的地址'
  if (source === 'BROWSER_GPS') return '浏览器定位'
  return ''
})
const PARAM_LABELS: Record<string, string> = { newFacilityCount: '优化预算 k', serviceThresholdMeters: '服务半径' }
const paramRows = computed(() => {
  const params = agent.draft?.parameters ?? {}
  return Object.entries(params)
    .filter(([name, item]) => item
      && item.source !== 'APPLICATION_DEFAULT'
      // AUTO_ESTIMATED count is an internal optimizer budget, not a recommendation.
      // Do not show it in the pre-analysis UI; the final selected count comes from GIS/MCLP result.
      && !(name === 'newFacilityCount' && item.source === 'AUTO_ESTIMATED'))
    .map(([name, item]) => {
      const value = item.validationStatus === 'VALID' ? item.effectiveValue : item.value
      const suffix = name === 'newFacilityCount' ? ' 家' : name === 'serviceThresholdMeters' ? ' 米' : ''
      return {
        name,
        label: name === 'newFacilityCount'
          ? (item.source === 'AUTO_ESTIMATED' ? '初始优化预算 k' : '优化预算 k')
          : (PARAM_LABELS[name] ?? name),
        text: value === null || value === undefined ? '待补充' : `${value}${suffix}`,
        source: item.source ?? '',
      }
    })
})
const startedHere = computed(() => Boolean(agent.draft?.startedTaskId) && agent.draft?.startedTaskId === taskStore.taskId)
const startDisabled = computed(() => !agent.canConfirm || agent.starting || taskStore.isActive || startedHere.value)
const startTitle = computed(() => {
  if (startedHere.value) return '本轮草稿已创建分析任务'
  if (taskStore.isActive) return '当前任务仍在执行，请等待完成或取消后再开始新的分析'
  if (agent.starting) return '正在创建任务…'
  if (agent.needsClarification) return '还需要补充下方澄清卡中的参数'
  return agent.canConfirm ? '按此区域与参数创建任务' : '参数尚未就绪'
})
</script>

<template>
  <article
    v-if="region"
    class="region-confirm-card"
    aria-label="区域解析确认卡"
    data-testid="region-confirm-card"
    :data-region-id="region.regionId"
    :data-draft-version="agent.draftVersion"
    :data-confirm-ready="String(agent.canConfirm)"
    :data-token-present="String(Boolean(agent.confirmationToken))"
  >
    <header class="rc-head">
      <div class="rc-title">
        <span class="rc-icon" aria-hidden="true">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M10 17s5-4.2 5-8.5A5 5 0 0 0 5 8.5C5 12.8 10 17 10 17Z" /><circle cx="10" cy="8.5" r="1.6" /></svg>
        </span>
        区域已锁定 · 待确认
      </div>
      <span class="badge badge-blue">{{ regionTypeText(region.regionType) }}</span>
    </header>
    <div class="rc-name" :title="displayName">{{ displayName }}</div>
    <dl class="rc-meta">
      <div v-if="region.radiusMeters">
        <dt>分析范围半径</dt>
        <dd>{{ Number(region.radiusMeters) }} 米（区域边界）</dd>
      </div>
      <div v-if="providerAddress">
        <dt>高德解析地址</dt>
        <dd>{{ providerAddress }}</dd>
      </div>
      <div>
        <dt>来源</dt>
        <dd>{{ sourceLabel }}</dd>
      </div>
      <div v-if="region.locationName">
        <dt>中心地点</dt>
        <dd>{{ region.locationName }}</dd>
      </div>
      <div v-if="centerSourceLabel">
        <dt>中心位置来源</dt>
        <dd>
          {{ centerSourceLabel }}
          <template v-if="region.locationSource === 'BROWSER_GPS' && (region.locationAccuracyMeters ?? 0) > 0">
            · 精度约 ±{{ Math.round(region.locationAccuracyMeters ?? 0) }} m
          </template>
        </dd>
      </div>
      <div>
        <dt>坐标</dt>
        <dd>展示 {{ region.sourceCoordinateSystem === 'GCJ02' ? 'GCJ-02 → 底图纠偏' : 'WGS84 → 底图纠偏' }} · 内部 {{ region.coordinateSystem }}</dd>
      </div>
      <div>
        <dt>几何</dt>
        <dd>{{ region.geometryType }} · 约 {{ formatAreaSquareMeters(region.areaSquareMeters) }} · {{ region.vertexCount }} 顶点</dd>
      </div>
    </dl>
    <div v-if="paramRows.length" class="rc-params" data-testid="confirm-params" :data-draft-version="agent.draftVersion">
      <span v-for="row in paramRows" :key="row.name" class="rc-param" :data-testid="`confirm-param-${row.name}`">
        {{ row.label }}：<strong>{{ row.text }}</strong>
        <em v-if="row.source">{{ row.source === 'AUTO_ESTIMATED' ? '面积配额自动估算，仅作算法输入，非最终推荐' : row.source === 'USER_EXPLICIT' ? '用户指定' : '需求解析' }}</em>
      </span>
    </div>
    <p v-if="startedHere" class="rc-note ok">
      已提交分析任务 <span class="mono">{{ agent.draft?.startedTaskId }}</span>。如需调整，继续对话后再开始。
    </p>
    <p v-else-if="agent.needsClarification" class="rc-note warn">区域与地图已就绪；还需补充下方澄清卡里的参数才能开始分析。</p>
    <p v-else class="rc-note">已在地图上定位该区域。确认无误后点击「开始分析」；未确认前不会创建长耗时任务。</p>
    <div class="rc-actions">
      <button class="btn btn-primary btn-sm" type="button" :disabled="startDisabled" :title="startTitle" data-testid="confirm-start" @click="start">
        <span v-if="agent.starting" class="spinner spinner-light"></span>
        {{ agent.starting ? '创建中…' : startedHere ? '已提交分析' : '开始分析' }}
      </button>
    </div>
  </article>
</template>

<style scoped>
.rc-params {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 6px;
  font-size: 11px;
  color: #334155;
}
.rc-params em {
  font-style: normal;
  color: #64748b;
  margin-left: 2px;
}
.region-confirm-card {
  margin-left: 33px;
  border: 1px solid #bfdbfe;
  border-radius: 11px;
  background: linear-gradient(135deg, #f8fbff 0%, #ffffff 70%);
  box-shadow: var(--shadow-sm);
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  max-width: calc(100% - 33px);
}
.rc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.rc-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  font-weight: 800;
  color: #1d4ed8;
}
.rc-icon {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  background: #dbeafe;
  color: #2563eb;
}
.rc-name {
  font-size: 13px;
  font-weight: 800;
  color: #0f172a;
  line-height: 1.4;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.rc-meta {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.rc-meta div {
  display: flex;
  gap: 6px;
  font-size: 10.5px;
  line-height: 1.5;
}
.rc-meta dt {
  flex: none;
  width: 30px;
  color: #94a3b8;
  font-weight: 600;
}
.rc-meta dd {
  margin: 0;
  color: #475569;
  word-break: break-word;
}
.rc-note {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.5;
  color: #64748b;
}
.rc-note.warn {
  color: #92400e;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 6px;
  padding: 4px 6px;
}
.rc-note.ok {
  color: #166534;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 6px;
  padding: 4px 6px;
}
.rc-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 2px;
}
.rc-actions .btn {
  height: 26px;
  padding: 0 9px;
  font-size: 10.5px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
</style>
