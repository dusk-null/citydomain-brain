<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'

import { useAgentStore } from '@/stores/agent'
import { formatAreaSquareMeters } from '@/utils/format'

const agent = useAgentStore()
const router = useRouter()

const region = computed(() => agent.pendingDrawingRegion)
const busy = computed(() => agent.parsing || agent.starting)

async function confirm(): Promise<void> {
  if (busy.value) return
  const taskId = await agent.confirmPendingDrawing()
  if (taskId) await router.push({ name: 'task', params: { taskId } })
}
</script>

<template>
  <article v-if="region" class="pending-drawing-card" aria-label="待确认的绘制区域" data-testid="pending-drawing-card">
    <header class="pd-head">
      <strong>已框选区域 · 等待你确认</strong>
      <span class="badge badge-blue">待确认</span>
    </header>
    <div class="pd-meta">
      <span>地图绘制</span>
      <span>{{ region.geometryType }} · 约 {{ formatAreaSquareMeters(region.areaSquareMeters) }} · {{ region.vertexCount }} 顶点</span>
    </div>
    <p class="pd-note">还没有开始分析。请先核对左上角的地图范围；如果圈错了，可重新绘制。点击下方按钮确认后才会开始分析。</p>
    <button
      class="btn btn-primary btn-sm"
      type="button"
      :disabled="busy"
      data-testid="confirm-drawn-region"
      @click="confirm"
    >
      <span v-if="busy" class="spinner spinner-light"></span>
      {{ agent.parsing ? '正在准备分析…' : agent.starting ? '正在创建任务…' : '确认区域并开始分析' }}
    </button>
  </article>
</template>

<style scoped>
.pending-drawing-card {
  margin: 6px 0 10px 33px;
  max-width: calc(100% - 33px);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid #bfdbfe;
  border-radius: 11px;
  background: linear-gradient(135deg, #eff6ff 0%, #ffffff 75%);
  box-shadow: var(--shadow-sm);
}
.pd-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  color: #1d4ed8;
}
.pd-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  font-size: 10.5px;
  color: #475569;
}
.pd-note {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.55;
  color: #64748b;
}
.pending-drawing-card .btn {
  align-self: flex-start;
}
</style>
