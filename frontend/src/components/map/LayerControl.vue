<script setup lang="ts">
import { computed, ref } from 'vue'

import { useMapStore } from '@/stores/map'
import { useTaskStore } from '@/stores/task'

const taskStore = useTaskStore()
const mapStore = useMapStore()
const collapsed = ref(false)

const layers = computed(() => taskStore.layersMeta)

const SWATCH: Record<string, { color: string; shape: 'polygon' | 'line' | 'dot' | 'ring' }> = {
  region: { color: '#0f172a', shape: 'polygon' },
  coverage: { color: '#2563eb', shape: 'polygon' },
  uncovered_areas: { color: '#ea580c', shape: 'polygon' },
  facilities: { color: '#dc2626', shape: 'dot' },
  candidates: { color: '#059669', shape: 'ring' },
  candidate_service_areas: { color: '#059669', shape: 'polygon' },
  demand_proxy: { color: '#6366f1', shape: 'dot' },
  walking_blind_spots: { color: '#ef4444', shape: 'dot' },
  walking_after_coverage: { color: '#10b981', shape: 'dot' },
  roads: { color: '#94a3b8', shape: 'line' },
  waterways: { color: '#38bdf8', shape: 'line' },
  bridges: { color: '#7c3aed', shape: 'line' },
}

function swatchOf(layerId: string) {
  return SWATCH[layerId] ?? { color: '#64748b', shape: 'polygon' }
}

function qualityText(layerId: string): string {
  const meta = layers.value.find((l) => l.layerId === layerId)
  if (!meta) return ''
  return [meta.qualityStatus, meta.isProxy ? '代理估计' : '', ...(meta.warnings ?? [])].filter(Boolean).join('\n')
}
</script>

<template>
  <section v-if="layers.length" class="layer-control card">
    <header class="lc-head">
      <div class="lc-title">
        <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5"><path d="m10 3 7 4-7 4-7-4 7-4Zm-7 8 7 4 7-4M3 14l7 4 7-4" /></svg>
        图层控制
        <span class="lc-count">{{ layers.length }}</span>
      </div>
      <button class="link-btn small" type="button" @click="collapsed = !collapsed">{{ collapsed ? '展开' : '收起' }}</button>
    </header>
    <div v-if="!collapsed" class="lc-body scroll-thin">
      <label v-for="layer in layers" :key="layer.layerId" class="lc-row" :title="qualityText(layer.layerId)">
        <input
          type="checkbox"
          :checked="mapStore.isVisible(layer.layerId)"
          @change="mapStore.setLayerVisible(layer.layerId, ($event.target as HTMLInputElement).checked)"
        />
        <span class="lc-swatch" :class="`shape-${swatchOf(layer.layerId).shape}`" :style="{ '--swatch': swatchOf(layer.layerId).color }"></span>
        <span class="lc-name">{{ layer.title }}</span>
        <span v-if="taskStore.isLayerLoading(layer.layerId)" class="spinner" style="width: 10px; height: 10px; border-width: 1.5px"></span>
        <span v-else class="lc-count-num">{{ layer.featureCount }}</span>
        <span
          v-if="layer.qualityStatus !== 'GOOD' || layer.warnings?.length"
          class="lc-warn"
          :class="layer.isProxy ? 'proxy' : ''"
          :title="qualityText(layer.layerId)"
        >{{ layer.isProxy ? '代理' : layer.qualityStatus === 'INSUFFICIENT' ? '!' : '注' }}</span>
      </label>
      <div v-if="taskStore.isMock" class="lc-mock-note">当前任务生效数据模式为 MOCK（模拟数据）</div>
      <div v-if="layers.some((l) => l.layerId === 'candidates')" class="lc-candidate-note">
        地图仅标出 MCLP 推荐选中点；其余候选在右侧「候选点」列表查看（点击某行会临时高亮）
      </div>
      <div v-if="Object.keys(taskStore.layerErrors).length" class="lc-error">
        部分图层加载失败：{{ Object.values(taskStore.layerErrors).join('；') }}
      </div>
    </div>
  </section>
</template>

<style scoped>
.layer-control {
  position: absolute;
  top: 12px;
  right: 12px;
  width: 236px;
  max-width: calc(100% - 24px);
  z-index: 6;
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(6px);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.lc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
}
.lc-title {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 700;
  color: var(--text);
}
.lc-count {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 17px;
  padding: 0 5px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #64748b;
  font-size: 10px;
  font-weight: 600;
}
.lc-body {
  padding: 5px 6px 6px;
  max-height: 252px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.lc-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 5px;
  border-radius: 6px;
  font-size: 11.5px;
  cursor: pointer;
  user-select: none;
}
.lc-row:hover {
  background: #f8fafc;
}
.lc-row input {
  accent-color: var(--primary);
  width: 13px;
  height: 13px;
  margin: 0;
  cursor: pointer;
  flex: none;
}
.lc-swatch {
  width: 12px;
  height: 12px;
  flex: none;
  display: inline-block;
  --swatch: #64748b;
}
.shape-polygon {
  background: color-mix(in srgb, var(--swatch) 24%, transparent);
  border: 1.5px solid var(--swatch);
  border-radius: 2px;
}
.shape-line {
  height: 3px;
  width: 14px;
  background: var(--swatch);
  border-radius: 2px;
}
.shape-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--swatch);
  border: 1.5px solid #ffffff;
  box-shadow: 0 0 0 1px var(--swatch);
  margin: 0 1px;
}
.shape-ring {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  border: 2.5px solid var(--swatch);
  background: #ffffff;
  margin: 0 1px;
}
.lc-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
}
.lc-count-num {
  color: #94a3b8;
  font-size: 10px;
  font-family: var(--font-mono);
  flex: none;
}
.lc-warn {
  display: inline-grid;
  place-items: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fef3c7;
  color: #92400e;
  font-size: 9px;
  font-weight: 700;
  flex: none;
}
.lc-warn.proxy {
  width: auto;
  padding: 0 4px;
  border-radius: 5px;
  background: #ede9fe;
  color: #6d28d9;
  font-size: 9px;
}
.lc-mock-note {
  margin-top: 4px;
  padding: 5px 6px;
  border-radius: 6px;
  background: #fff7ed;
  border: 1px solid #fed7aa;
  color: #9a3412;
  font-size: 10px;
  line-height: 1.45;
}
.lc-error {
  margin-top: 4px;
  padding: 5px 6px;
  border-radius: 6px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 10px;
}
.lc-candidate-note {
  margin-top: 4px;
  padding: 5px 6px;
  border-radius: 6px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 10px;
  line-height: 1.45;
}
</style>
