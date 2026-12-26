/** 地图引擎选择器 + 独立地点搜索：
 * - 配置了 VITE_AMAP_JS_KEY + VITE_AMAP_SECURITY_CODE 且脚本加载成功 → 高德地图 JS API 2.0 底图；
 * - 未配置、加载失败或地图初始化失败 → 自动回退内置 WGS84 SVG 矢量地图（离线兜底），并显示回退原因提示。
 */
<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref } from 'vue'

import { useGeolocationStore } from '@/stores/geolocation'
import { errorMessage, loadAmapJsApi } from '@/utils/amapLoader'

import MapLocationSearch from './MapLocationSearch.vue'

// 两套地图画布体积较大且互斥，按需异步加载，避免首屏同时打包与解析
const AMapMapCanvas = defineAsyncComponent(() => import('./AMapMapCanvas.vue'))
const VectorMapCanvas = defineAsyncComponent(() => import('./VectorMapCanvas.vue'))

type Engine = 'loading' | 'amap' | 'vector'

const amapKey = (import.meta.env.VITE_AMAP_JS_KEY || '').trim()
const securityCode = (import.meta.env.VITE_AMAP_SECURITY_CODE || '').trim()

const engine = ref<Engine>(amapKey ? 'loading' : 'vector')
const fallbackReason = ref('')
let unmounted = false
const geolocationStore = useGeolocationStore()
const selectedLocation = computed(() => geolocationStore.selectedLocation)
const selectedLocationName = computed(() => selectedLocation.value?.name || '我的真实位置')
const selectedLocationSourceLabel = computed(() => {
  if (selectedLocation.value?.source === 'MAP_POI') return '地图地点'
  if (selectedLocation.value?.source === 'ADDRESS') return '用户提供地址'
  return '浏览器定位'
})
const selectedLocationAccuracyLabel = computed(() => {
  const accuracy = selectedLocation.value?.accuracy
  if (selectedLocation.value?.source !== 'BROWSER_GPS' || !accuracy || accuracy <= 0) return ''
  return accuracy >= 1000 ? `约 ±${(accuracy / 1000).toFixed(1)} km` : `约 ±${Math.round(accuracy)} m`
})

onMounted(async () => {
  if (!amapKey) {
    engine.value = 'vector'
    return
  }
  try {
    await loadAmapJsApi(amapKey, securityCode)
    if (unmounted) return
    engine.value = 'amap'
  } catch (error) {
    if (unmounted) return
    fallbackReason.value = errorMessage(error)
    engine.value = 'vector'
  }
})

function onAmapFallback(reason: string) {
  if (unmounted) return
  fallbackReason.value = reason
  engine.value = 'vector'
}

onBeforeUnmount(() => {
  unmounted = true
})
</script>

<template>
  <div class="map-engine-shell" :class="{ 'has-geo-error': Boolean(geolocationStore.error) }">
    <div class="map-search-anchor">
      <MapLocationSearch />
      <div v-if="geolocationStore.error" class="geo-error" role="alert">
        {{ geolocationStore.error }}
      </div>
    </div>
    <div v-if="selectedLocation" class="map-selected-location" data-testid="selected-location-status" role="status">
      <span><b>当前选定位置：</b>{{ selectedLocationName }}</span>
      <span><b>位置来源：</b>{{ selectedLocationSourceLabel }}</span>
      <span><b>坐标系：</b>WGS84（内部标准）</span>
      <span v-if="selectedLocationAccuracyLabel"><b>定位精度：</b>{{ selectedLocationAccuracyLabel }}</span>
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
.map-search-anchor {
  position: absolute;
  top: 12px;
  left: 12px;
  z-index: 15;
  width: min(310px, calc(100% - 260px));
  min-width: 210px;
}
.geo-error {
  margin-top: 5px;
  padding: 6px 8px;
  border: 1px solid #d2ba8f;
  border-left: 3px solid var(--warning);
  border-radius: 2px;
  background: rgba(248, 240, 223, 0.98);
  color: #704c1c;
  font-size: 10px;
  line-height: 1.5;
  box-shadow: 0 1px 2px rgba(32, 37, 34, 0.08);
}
/* 搜索框固定在地图左上；原生工具栏下移，避免两个控件重叠竞争。 */
:deep(.map-toolbar) {
  top: 58px !important;
}
.map-engine-shell.has-geo-error :deep(.map-toolbar) {
  top: 104px !important;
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
  background: #e8e6df;
}
.engine-fallback-note {
  position: absolute;
  top: auto;
  bottom: 30px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 30;
  max-width: 46%;
  background: rgba(255, 251, 235, 0.97);
  border: 1px solid #c7a86b;
  color: #7c5418;
  border-radius: 2px;
  padding: 4px 10px;
  font-size: 10.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  pointer-events: auto;
  box-shadow: none;
}
.map-selected-location {
  position: absolute;
  left: 12px;
  bottom: 34px;
  z-index: 18;
  display: flex;
  flex-wrap: wrap;
  gap: 3px 12px;
  max-width: calc(100% - 230px);
  padding: 4px 9px;
  border: 1px solid var(--border-strong);
  border-radius: 2px;
  background: rgba(251, 250, 246, 0.96);
  color: #48534f;
  font-size: 10px;
  line-height: 1.55;
  box-shadow: 0 1px 2px rgba(32, 37, 34, 0.08);
  pointer-events: none;
}
.map-selected-location b { color: #263b36; font-weight: 600; }
@media (max-width: 900px) {
  .map-search-anchor {
    top: 8px;
    left: 8px;
    width: min(250px, calc(100% - 16px));
    min-width: 0;
  }
  :deep(.map-toolbar) {
    top: 52px !important;
  }
  .map-engine-shell.has-geo-error :deep(.map-toolbar) {
    top: 100px !important;
  }
  .engine-fallback-note {
    bottom: 32px;
    max-width: 86%;
  }
  .map-selected-location {
    left: 8px;
    right: 8px;
    bottom: 34px;
    max-width: none;
  }
}
</style>
