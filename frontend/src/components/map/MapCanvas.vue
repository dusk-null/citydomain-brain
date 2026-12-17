/** 地图引擎选择器：
 * - 配置了 VITE_AMAP_JS_KEY + VITE_AMAP_SECURITY_CODE 且脚本加载成功 → 高德地图 JS API 2.0 底图；
 * - 未配置、加载失败或地图初始化失败 → 自动回退内置 WGS84 SVG 矢量地图（离线兜底），并显示回退原因提示。
 */
<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { errorMessage, loadAmapJsApi } from '@/utils/amapLoader'

import AMapMapCanvas from './AMapMapCanvas.vue'
import VectorMapCanvas from './VectorMapCanvas.vue'

type Engine = 'loading' | 'amap' | 'vector'

const amapKey = (import.meta.env.VITE_AMAP_JS_KEY || '').trim()
const securityCode = (import.meta.env.VITE_AMAP_SECURITY_CODE || '').trim()

const engine = ref<Engine>(amapKey ? 'loading' : 'vector')
const fallbackReason = ref('')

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
  background: #f4f7fb;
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
