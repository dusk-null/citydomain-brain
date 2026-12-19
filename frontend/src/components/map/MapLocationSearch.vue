<script setup lang="ts">
import { ref } from 'vue'

import { parseAgentMessage } from '@/api/agent'
import { apiErrorMessage } from '@/api/http'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'

const regionStore = useRegionStore()
const mapStore = useMapStore()
const query = ref('')
const searching = ref(false)
const feedback = ref('')

async function locate(): Promise<void> {
  const text = query.value.trim()
  if (!text || searching.value) return
  searching.value = true
  feedback.value = ''
  try {
    // 独立地点搜索是地点输入，不是完整分析需求；给后端解析器补充最小分析语义，
    // 不改变用户输入的地点/半径文本，也不在前端解析或生成区域几何。
    const prompt = /(分析|覆盖|选址|药店)/.test(text)
      ? text
      : /(附近|周边)/.test(text)
        ? `在${text}内分析药店覆盖`
        : `分析${text}的药店覆盖`
    const response = await parseAgentMessage({
      sessionId: `mapsearch_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`,
      userPrompt: prompt,
    })
    if (!response.supported) {
      feedback.value = response.unsupportedReason || response.reply || '该需求暂不支持在地图上定位'
      return
    }
    if (!response.regionResolved) {
      feedback.value = response.regionError?.message || response.reply || '未能解析该地点，请尝试行政区名称或“地址 + 半径”'
      return
    }
    regionStore.setCurrent(response.regionResolved)
    mapStore.requestFit()
    feedback.value = `已定位：${response.regionResolved.name || response.regionResolved.formattedAddress || '分析区域'}`
    query.value = ''
  } catch (error) {
    feedback.value = `定位失败：${apiErrorMessage(error)}`
  } finally {
    searching.value = false
  }
}
</script>

<template>
  <form class="location-search" role="search" aria-label="地图地点搜索" @submit.prevent="locate">
    <div class="ls-row">
      <span class="ls-mark" aria-hidden="true">
        <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6">
          <circle cx="8.2" cy="8.2" r="4.7" />
          <path d="m11.7 11.7 4.6 4.6" stroke-linecap="round" />
        </svg>
      </span>
      <input
        v-model="query"
        class="ls-input"
        type="search"
        maxlength="200"
        aria-label="搜索行政区或地址范围"
        placeholder="行政区 / 地址范围，如 南山区 或 深圳大学附近 1 公里"
        :disabled="searching"
      />
      <button class="ls-submit" type="submit" :disabled="searching || !query.trim()">
        {{ searching ? '定位中' : '定位' }}
      </button>
    </div>
    <div v-if="feedback" class="ls-feedback" :class="{ error: feedback.startsWith('定位失败') || feedback.startsWith('未能') }" role="status">
      {{ feedback }}
    </div>
  </form>
</template>

<style scoped>
.location-search {
  background: rgba(251, 250, 246, 0.98);
  border: 1px solid var(--border-strong);
  border-radius: 2px;
  box-shadow: 0 1px 3px rgba(32, 37, 34, 0.12);
  padding: 4px 5px;
}
.ls-row { display: flex; align-items: center; gap: 5px; }
.ls-mark { color: var(--muted); display: inline-flex; padding-left: 2px; flex: none; }
.ls-input {
  flex: 1;
  min-width: 0;
  height: 28px;
  padding: 0 5px;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--text);
  font-size: 11px;
}
.ls-input::placeholder { color: #8f938a; }
.ls-submit {
  flex: none;
  height: 26px;
  padding: 0 9px;
  border: 1px solid var(--primary);
  border-radius: 2px;
  background: var(--primary);
  color: #fbfaf6;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.04em;
}
.ls-submit:disabled { opacity: 0.45; cursor: not-allowed; }
.ls-feedback {
  margin: 4px 2px 1px 23px;
  font-size: 9.5px;
  line-height: 1.45;
  color: var(--primary);
}
.ls-feedback.error { color: var(--danger); }
</style>
