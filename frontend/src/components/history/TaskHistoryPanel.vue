<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { apiErrorMessage } from '@/api/http'
import { getRegion } from '@/api/regions'
import { listTaskHistory, type TaskHistoryItem } from '@/api/tasks'
import { useAgentStore } from '@/stores/agent'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'

const emit = defineEmits<{ (event: 'close'): void }>()
const router = useRouter()
const agent = useAgentStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()

const PAGE_SIZE = 20
const items = ref<TaskHistoryItem[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref<string | null>(null)
const openingId = ref<string | null>(null)

const STATUS_TEXT: Record<string, string> = {
  QUEUED: '排队中',
  RUNNING: '执行中',
  WAITING_CLARIFICATION: '等待补充',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}

function statusText(value: string): string {
  return STATUS_TEXT[value] ?? value
}

function statusClass(value: string): string {
  if (value === 'COMPLETED') return 'badge-green'
  if (value === 'FAILED') return 'badge-red'
  if (value === 'WAITING_CLARIFICATION') return 'badge-amber'
  if (value === 'CANCELLED') return 'badge-gray'
  return 'badge-blue'
}

function formatWhen(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}

function formatArea(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '面积未记录'
  return `约 ${(Number(value) / 1_000_000).toFixed(2)} km²`
}

function formatPercent(value?: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return '覆盖率 —'
  return `面积覆盖 ${(Number(value) * 100).toFixed(1)}%`
}

async function load(reset = true): Promise<void> {
  if (loading.value) return
  if (reset) {
    items.value = []
    total.value = 0
  }
  loading.value = true
  error.value = null
  try {
    const page = await listTaskHistory(PAGE_SIZE, reset ? 0 : items.value.length, agent.sessionId)
    items.value = reset ? page.items : [...items.value, ...page.items]
    total.value = page.total
  } catch (err) {
    error.value = apiErrorMessage(err)
  } finally {
    loading.value = false
  }
}

async function openItem(item: TaskHistoryItem): Promise<void> {
  if (openingId.value) return
  openingId.value = item.taskId
  error.value = null
  try {
    // Restore the saved analysis boundary so the map/label match the chosen history item.
    try {
      const region = await getRegion(item.regionId || '')
      if (region?.regionId) regionStore.setCurrent(region)
    } catch {
      /* Region may not exist for an old record; the task result layers can still be opened. */
    }
    agent.clearRegionSelection()
    const same = router.currentRoute.value.name === 'task' && router.currentRoute.value.params.taskId === item.taskId
    if (same) await taskStore.attach(item.taskId)
    else await router.push({ name: 'task', params: { taskId: item.taskId } })
    emit('close')
  } catch (err) {
    error.value = apiErrorMessage(err)
  } finally {
    openingId.value = null
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') emit('close')
}

onMounted(() => {
  void load()
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <div class="history-overlay" role="presentation" @click.self="emit('close')">
    <section class="history-dialog" role="dialog" aria-modal="true" aria-label="历史分析记录" data-testid="task-history-panel">
      <header class="history-head">
        <div>
          <div class="history-kicker">ANALYSIS ARCHIVE</div>
          <h2>历史分析</h2>
          <p>点击任意记录可重新查看当时的区域、参数、指标、候选点与导出报告。</p>
        </div>
        <button class="history-close" type="button" aria-label="关闭历史分析" @click="emit('close')">×</button>
      </header>

      <div v-if="error" class="history-error" role="alert">
        <span>{{ error }}</span>
        <button type="button" @click="load(true)">重试</button>
      </div>

      <div class="history-list scroll-thin">
        <div v-if="loading && !items.length" class="history-empty"><span class="spinner"></span> 正在读取历史分析…</div>
        <div v-else-if="!loading && !items.length" class="history-empty">还没有历史分析记录。完成一次分析后会显示在这里。</div>
        <button
          v-for="item in items"
          :key="item.taskId"
          type="button"
          class="history-item"
          :disabled="Boolean(openingId)"
          :data-testid="`history-item-${item.taskId}`"
          @click="openItem(item)"
        >
          <div class="hi-top">
            <strong class="hi-region">{{ item.regionName || '分析区域' }}</strong>
            <span class="badge" :class="statusClass(item.status)">{{ openingId === item.taskId ? '正在打开…' : statusText(item.status) }}</span>
          </div>
          <div class="hi-prompt">{{ item.displayPrompt || item.userPrompt || '药店分析' }}</div>
          <div class="hi-meta">
            <span>{{ formatWhen(item.createdAt) }}</span>
            <span>{{ formatArea(item.regionAreaSquareMeters) }}</span>
            <span v-if="item.status === 'COMPLETED'">{{ formatPercent(item.areaCoverageRatio) }}</span>
            <span v-if="item.status === 'COMPLETED' && item.suggestedFacilityCount !== null && item.suggestedFacilityCount !== undefined">业务建议 {{ item.suggestedFacilityCount }} 家</span>
            <span v-if="item.effectiveDataMode">{{ item.effectiveDataMode }}</span>
          </div>
          <div class="hi-bottom">
            <span class="mono">{{ item.taskId }}</span>
            <span v-if="item.hasResult" class="hi-open">重新查看分析结果 →</span>
            <span v-else-if="item.errorCode" class="hi-failed">{{ item.errorCode }} · 查看任务详情 →</span>
            <span v-else class="hi-open">查看任务 →</span>
          </div>
        </button>
      </div>

      <footer v-if="items.length" class="history-foot">
        <span>共 {{ total }} 条历史分析，已显示 {{ items.length }} 条</span>
        <button v-if="items.length < total" class="btn btn-sm btn-ghost" type="button" :disabled="loading" @click="load(false)">
          {{ loading ? '加载中…' : '加载更多' }}
        </button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.history-overlay {
  position: fixed;
  inset: 0;
  z-index: 3000;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.36);
  backdrop-filter: blur(2px);
}
.history-dialog {
  width: min(760px, calc(100vw - 32px));
  max-height: min(82vh, 760px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel, #fff);
  box-shadow: 0 18px 50px rgba(15, 23, 42, 0.24);
}
.history-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 12px;
  border-bottom: 1px solid var(--border);
}
.history-kicker { font-family: var(--font-mono); font-size: 9px; letter-spacing: 0.12em; color: var(--primary); }
.history-head h2 { margin: 4px 0 3px; font-size: 18px; color: var(--text); }
.history-head p { margin: 0; font-size: 11px; color: var(--muted); line-height: 1.55; }
.history-close { border: 0; background: transparent; color: var(--muted); font-size: 24px; line-height: 1; cursor: pointer; padding: 0 2px; }
.history-close:hover { color: var(--text); }
.history-error {
  margin: 10px 14px 0;
  padding: 8px 10px;
  display: flex;
  justify-content: space-between;
  gap: 10px;
  border: 1px solid #fecaca;
  border-radius: 8px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 11px;
}
.history-error button { border: 0; background: transparent; color: inherit; text-decoration: underline; cursor: pointer; }
.history-list { flex: 1; min-height: 120px; overflow-y: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 8px; }
.history-empty { padding: 34px 12px; display: flex; align-items: center; justify-content: center; gap: 8px; font-size: 12px; color: var(--muted); }
.history-item {
  width: 100%;
  text-align: left;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel, #fff);
  color: var(--text);
  cursor: pointer;
  transition: border-color 0.12s, box-shadow 0.12s, transform 0.12s;
}
.history-item:hover:not(:disabled) { border-color: var(--primary); box-shadow: var(--shadow-sm); transform: translateY(-1px); }
.history-item:disabled { cursor: wait; opacity: 0.75; }
.hi-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.hi-region { font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hi-prompt { font-size: 11px; color: var(--text-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hi-meta { display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 10px; color: var(--muted); }
.hi-bottom { display: flex; justify-content: space-between; gap: 8px; font-size: 10px; color: var(--muted); }
.hi-open { color: var(--primary); font-weight: 600; }
.hi-failed { color: var(--danger); }
.history-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 9px 16px; border-top: 1px solid var(--border); font-size: 10px; color: var(--muted); }
</style>
