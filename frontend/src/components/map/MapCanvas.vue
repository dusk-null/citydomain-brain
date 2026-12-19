/** 地图引擎选择器：
 * - 配置了 VITE_AMAP_JS_KEY + VITE_AMAP_SECURITY_CODE 且脚本加载成功 → 高德地图 JS API 2.0 底图；
 * - 未配置、加载失败或地图初始化失败 → 自动回退内置 WGS84 SVG 矢量地图（离线兜底），并显示回退原因提示。
 */
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { useAgentStore } from '@/stores/agent'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'
import { errorMessage, loadAmapJsApi } from '@/utils/amapLoader'

import AMapMapCanvas from './AMapMapCanvas.vue'
import VectorMapCanvas from './VectorMapCanvas.vue'

type Engine = 'loading' | 'amap' | 'vector'

const amapKey = (import.meta.env.VITE_AMAP_JS_KEY || '').trim()
const securityCode = (import.meta.env.VITE_AMAP_SECURITY_CODE || '').trim()

const engine = ref<Engine>(amapKey ? 'loading' : 'vector')
const fallbackReason = ref('')
const agentStore = useAgentStore()
const mapStore = useMapStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()

const dataMode = computed(() =>
  taskStore.task?.effectiveDataMode ?? taskStore.result?.dataMode.effectiveDataMode ?? agentStore.dataMode,
)
const regionName = computed(() => regionStore.current?.name || regionStore.current?.formattedAddress || '未定义分析区域')
const selectedCandidate = computed(() => {
  const id = mapStore.selectedCandidateId
  if (!id) return null
  return taskStore.candidates?.items.find((item) => item.candidateId === id) ?? null
})
const layerSummary = computed(() => {
  const visible = taskStore.layersMeta.filter((layer) => mapStore.isVisible(layer.layerId)).length
  return taskStore.layersMeta.length ? `${visible} / ${taskStore.layersMeta.length} 图层可见` : '等待空间图层'
})

onMounted(async () => {
  if (!amapKey) {
    engine.value = 'vector'
    return
  }
  try {
    await loadAmapJsApi(amapKey, securityCode)
    engine.value = 'amap'
  } catch (error) {
    fallbackReason.value = errorMessage(error)
    engine.value = 'vector'
  }
})

function onAmapFallback(reason: string) {
  fallbackReason.value = reason
  engine.value = 'vector'
}
</script>

<template>
  <div class="map-engine-shell">
    <div class="map-readout">
      <div class="mr-kicker">MAP / SPATIAL VIEW</div>
      <div class="mr-title">{{ regionName }}</div>
      <div class="mr-line">
        <span class="mr-mode" :class="{ mock: dataMode === 'MOCK' }">{{ dataMode }}</span>
        <span>{{ layerSummary }}</span>
      </div>
      <div v-if="selectedCandidate" class="mr-selected">
        选中候选 <b class="mono">{{ selectedCandidate.candidateId }}</b>
        <span>{{ selectedCandidate.selectedByOptimization ? 'MCLP 组合解' : `单点评分 #${selectedCandidate.rank}` }}</span>
      </div>
    </div>
    <div class="map-legend-note">
      <span><i class="lg-dot facility"></i>现有药店</span>
      <span><i class="lg-ring"></i>候选选址</span>
      <span><i class="lg-area"></i>服务覆盖 / 未覆盖</span>
      <span class="mr-crs">WGS84 · EPSG:4326</span>
    </div>
    <div v-if="engine === 'loading'" class="engine-loading">
      <span class="spinner"></span>
      <span>正在加载高德地图 JS API 2.0 底图…</span>
    </div>
    <AMapMapCanvas
      v-else-if="engine === 'amap'"
      :amap-key="amapKey"
      :security-code="securityCode"
      @fallback="onAmapFallback"
    />
    <VectorMapCanvas v-else />
    <div
      v-if="engine === 'vector' && fallbackReason"
      class="engine-fallback-note"
      role="status"
      :title="fallbackReason"
    >
      高德底图加载失败，已回退内置矢量地图（悬停查看原因）
    </div>
  </div>
</template>

<style scoped>
.map-engine-shell {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 300px;
  overflow: hidden;
  background: #e8e6df;
}
.map-readout {
  position: absolute; top: 14px; left: 14px; z-index: 12; min-width: 178px; max-width: 250px;
  padding: 9px 11px 8px; background: rgba(251, 250, 246, 0.96); border: 1px solid var(--border-strong);
  box-shadow: 0 1px 2px rgba(32, 37, 34, 0.08); pointer-events: none;
}
.mr-kicker { font-family: var(--font-mono); font-size: 8px; letter-spacing: 0.12em; color: var(--muted); }
.mr-title { margin-top: 3px; font-size: 13px; font-weight: 650; letter-spacing: 0.01em; color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mr-line { display: flex; align-items: center; gap: 7px; margin-top: 4px; font-size: 9.5px; color: var(--muted); }
.mr-mode { font-family: var(--font-mono); font-size: 8px; border: 1px solid #aac2bc; color: var(--primary); padding: 1px 4px; letter-spacing: 0.04em; }
.mr-mode.mock { color: var(--orange); border-color: #ceb49e; background: var(--orange-soft); }
.mr-selected { margin-top: 6px; padding-top: 5px; border-top: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 4px 6px; font-size: 9.5px; color: var(--text-2); }
.mr-selected span { color: var(--muted); font-size: 9px; }
.map-legend-note {
  position: absolute; left: 14px; bottom: 12px; z-index: 12; display: flex; align-items: center; flex-wrap: wrap; gap: 5px 10px;
  padding: 5px 9px; background: rgba(251, 250, 246, 0.94); border: 1px solid var(--border); font-size: 9px; color: var(--text-2); pointer-events: none;
}
.map-legend-note span { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
.lg-dot, .lg-ring, .lg-area { width: 9px; height: 9px; display: inline-block; }
.lg-dot.facility { border-radius: 50%; background: #9d463d; border: 1.5px solid #fbfaf6; box-shadow: 0 0 0 1px #9d463d; }
.lg-ring { border-radius: 50%; border: 2px solid #1e5a54; background: var(--panel); }
.lg-area { border: 1px solid #6a9b8c; background: rgba(106, 155, 140, 0.28); }
.mr-crs { font-family: var(--font-mono); color: var(--muted); border-left: 1px solid var(--border); padding-left: 10px; }
@media (max-width: 900px) {
  .map-readout { top: 10px; left: 10px; min-width: 0; max-width: 190px; padding: 6px 8px; }
  .mr-kicker, .mr-line, .mr-selected { display: none; }
  .map-legend-note { left: 10px; right: 10px; bottom: 8px; font-size: 8.5px; }
  .mr-crs { display: none; }
}
.engine-loading {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: #475569;
  font-size: 12.5px;
  background: #f4f7fb;
}
.engine-fallback-note {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 30;
  max-width: 46%;
  background: rgba(255, 251, 235, 0.97);
  border: 1px solid #fcd34d;
  color: #92400e;
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 10.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: auto;
  box-shadow: 0 4px 12px -8px rgba(120, 53, 15, 0.4);
}
</style>
