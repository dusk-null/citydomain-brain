<script setup lang="ts">
import { computed } from 'vue'

import { useAgentStore } from '@/stores/agent'
import { regionTypeText } from '@/utils/format'

const agent = useAgentStore()

function fmtNumber(value: unknown): string {
  if (value === null || value === undefined) return ''
  const number = Number(value)
  if (!Number.isFinite(number)) return String(value)
  return Number.isInteger(number) ? String(number) : number.toFixed(1).replace(/\.0$/, '')
}

const regionText = computed(() => {
  const region = agent.draft?.regionResolved
  if (!region) return '区域：未选择'
  const rawName = region.name || region.formattedAddress || '当前分析区域'
  const name = region.regionType === 'ADMINISTRATIVE' && region.city && !rawName.startsWith(region.city) ? `${region.city}${rawName}` : rawName
  return `已选区域：${name} · ${regionTypeText(region.regionType)}`
})
const regionTitle = computed(() => {
  const region = agent.draft?.regionResolved
  if (!region) return '点击打开精确设置，选择行政区、地址 + 半径或在地图绘制区域'
  return `${region.name || region.formattedAddress || '当前区域'} · 源坐标 ${region.sourceCoordinateSystem} → 内部 ${region.coordinateSystem} · 面积 ${(region.areaSquareMeters / 1_000_000).toFixed(2)} km²。点击微调区域`
})
const hasRegion = computed(() => Boolean(agent.draft?.regionResolved))

const radius = computed(() => agent.draft?.parameters.serviceThresholdMeters)
const radiusText = computed(() => {
  if (radius.value?.validationStatus === 'VALID' && radius.value.effectiveValue !== null && radius.value.effectiveValue !== undefined) {
    return `半径 ${fmtNumber(radius.value.effectiveValue)}m`
  }
  if (agent.draft) return '半径待补充'
  return '半径 默认 800m'
})
const radiusTitle = computed(() => {
  const param = radius.value
  if (!param) return '服务半径尚未从对话解析；点击打开精确设置调整（待确认后生效）'
  return `服务半径 ${param.effectiveValue ?? param.value} 米 · 来源 ${sourceLabel(param.source)}。点击微调`
})

const count = computed(() => agent.draft?.parameters.newFacilityCount)
const countText = computed(() => {
  if (!agent.draft) return '新增数量待解析'
  if (!count.value || count.value.validationStatus !== 'VALID' || count.value.effectiveValue === null || count.value.effectiveValue === undefined) {
    return '新增数量待补充'
  }
  const value = Number(count.value.effectiveValue)
  return value === 0 ? '仅分析现状' : `新增 ${value} 家`
})
const countTitle = computed(() => {
  if (!count.value) return '尚未确定推荐新增数量；可回复“推荐 3 家”或“只分析现状”。点击打开精确设置'
  return `推荐新增 ${count.value.effectiveValue ?? count.value.value} 家 · 来源 ${sourceLabel(count.value.source)}${Number(count.value.effectiveValue) === 0 ? '（0 表示只分析现状，不启用选址优化）' : ''}。点击微调`
})

const modeTitle = computed(() => {
  if (agent.dataMode === 'MOCK') return 'MOCK：程序生成的模拟数据，仅用于演示。点击打开精确设置'
  if (agent.dataMode === 'AUTO') return 'AUTO：优先真实数据；仅后端允许时可整批降级 MOCK 并披露。点击打开精确设置'
  return 'REAL：只使用真实数据，失败会显式失败，绝不静默改用 MOCK。点击打开精确设置'
})

function sourceLabel(source: string | undefined): string {
  if (source === 'USER_EXPLICIT') return '用户显式输入'
  if (source === 'LLM_PARSED') return 'LLM 解析'
  if (source === 'APPLICATION_DEFAULT') return '行业默认值'
  return source ?? '未知'
}
</script>

<template>
  <section class="context-bar" aria-label="当前对话上下文">
    <div class="context-chips">
      <button
        type="button"
        class="ctx-chip region-chip"
        :class="{ empty: !hasRegion }"
        :title="regionTitle"
        data-testid="ctx-region"
        @click="agent.openSettings('region')"
      >
        <span class="ctx-dot" :class="{ on: hasRegion }"></span>
        <span class="ctx-label">{{ regionText }}</span>
      </button>
      <button type="button" class="ctx-chip" :title="radiusTitle" data-testid="ctx-radius" @click="agent.openSettings('radius')">
        {{ radiusText }}
      </button>
      <button
        type="button"
        class="ctx-chip"
        :class="{ warn: agent.draft && !count, covered: count && Number(count.effectiveValue) === 0 }"
        :title="countTitle"
        data-testid="ctx-count"
        @click="agent.openSettings('count')"
      >
        {{ countText }}
      </button>
      <button type="button" class="ctx-chip mode-chip" :class="`mode-${agent.dataMode.toLowerCase()}`" :title="modeTitle" data-testid="ctx-mode" @click="agent.openSettings('mode')">
        {{ agent.dataMode }}
      </button>
    </div>
    <div v-if="agent.parsing" class="ctx-status"><span class="spinner"></span> Agent 正在解析区域与参数…</div>
  </section>
</template>

<style scoped>
.context-bar {
  flex: none;
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 7px 8px;
  box-shadow: var(--shadow-sm);
}
.context-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.ctx-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  border: 1px solid #dbe3ee;
  background: #f8fafc;
  color: #334155;
  border-radius: 999px;
  padding: 3px 9px;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.45;
  transition:
    background 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease;
}
.ctx-chip:hover {
  border-color: #93c5fd;
  color: var(--primary-600);
  background: #eff6ff;
}
.ctx-chip.region-chip {
  max-width: 100%;
}
.ctx-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 228px;
}
.ctx-chip.empty {
  color: #64748b;
  border-style: dashed;
}
.ctx-chip.warn {
  color: #92400e;
  background: #fffbeb;
  border-color: #fcd34d;
}
.ctx-chip.covered {
  color: #0369a1;
  background: #eff6ff;
  border-color: #bfdbfe;
}
.ctx-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #cbd5e1;
  flex: none;
}
.ctx-dot.on {
  background: #10b981;
}
.mode-chip.mode-real {
  color: #166534;
  background: #f0fdf4;
  border-color: #bbf7d0;
  font-family: var(--font-mono);
  letter-spacing: 0.02em;
}
.mode-chip.mode-mock {
  color: #9a3412;
  background: #fff7ed;
  border-color: #fdba74;
  font-family: var(--font-mono);
}
.mode-chip.mode-auto {
  color: #92400e;
  background: #fffbeb;
  border-color: #fcd34d;
  font-family: var(--font-mono);
}
.ctx-status {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-top: 5px;
  font-size: 10.5px;
  color: #2563eb;
}
</style>
