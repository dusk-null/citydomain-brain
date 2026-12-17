<script setup lang="ts">
import { computed, ref } from 'vue'

import { eventLabel } from '@/api/events'
import { useTaskStore } from '@/stores/task'
import { dataModeText, formatDurationMs, formatTime, shortId, stageText, statusText } from '@/utils/format'

import ClarificationForm from './ClarificationForm.vue'

const taskStore = useTaskStore()
const showAllEvents = ref(false)
const cancelling = ref(false)

const task = computed(() => taskStore.task)
const status = computed(() => task.value?.status ?? 'QUEUED')
const canCancel = computed(() => ['QUEUED', 'RUNNING', 'WAITING_CLARIFICATION'].includes(status.value))
const isRunning = computed(() => ['QUEUED', 'RUNNING'].includes(status.value))
const statusBadgeClass = computed(() => {
  switch (status.value) {
    case 'COMPLETED':
      return 'badge-green'
    case 'FAILED':
      return 'badge-red'
    case 'CANCELLED':
      return 'badge-gray'
    case 'WAITING_CLARIFICATION':
      return 'badge-amber'
    default:
      return 'badge-blue'
  }
})
const visibleEvents = computed(() => {
  const list = taskStore.events
  if (showAllEvents.value) return list
  return list.slice(-4)
})
const fallback = computed(() => task.value?.dataModeFallback)
const reconnecting = computed(() => taskStore.streamState === 'reconnecting' || taskStore.streamState === 'connecting')

async function cancel() {
  cancelling.value = true
  try {
    await taskStore.cancel()
  } finally {
    cancelling.value = false
  }
}
</script>

<template>
  <section v-if="task" class="task-progress card">
    <header class="tp-head">
      <div class="tp-title-row">
        <span class="badge" :class="statusBadgeClass">
          <span v-if="isRunning" class="spinner" style="width: 9px; height: 9px; border-width: 1.5px"></span>
          {{ statusText(status) }}
        </span>
        <span v-if="stageText(task.currentStage) !== statusText(status)" class="tp-stage">{{ stageText(task.currentStage) }}</span>
      </div>
      <button v-if="canCancel" class="btn btn-sm btn-danger" type="button" :disabled="cancelling" @click="cancel">
        {{ cancelling ? '取消中…' : '取消任务' }}
      </button>
    </header>

    <div class="tp-meta">
      <span class="mono" :title="task.taskId">{{ shortId(task.taskId, 18) }}</span>
      <span>请求 {{ dataModeText(task.requestedDataMode) }}</span>
      <span v-if="task.effectiveDataMode">→ 生效 {{ dataModeText(task.effectiveDataMode) }}</span>
      <span v-if="task.startedAt">· {{ formatTime(task.startedAt) }} 开始</span>
    </div>

    <div v-if="isRunning" class="indeterminate" aria-label="执行中（不伪造百分比）"><i></i></div>

    <div v-if="fallback?.fallbackApplied" class="warn-box">
      <b>AUTO 已降级为 MOCK</b>：{{ fallback.reason }}
    </div>

    <div v-if="reconnecting && isRunning" class="info-box">
      事件流连接中断，正在重连（第 {{ taskStore.reconnectAttempt }} 次）；<b>后台任务不受影响</b>，重连后会先查询任务权威状态并补拉结果。
    </div>

    <div v-if="task.status === 'WAITING_CLARIFICATION'" class="clarify-wrap">
      <ClarificationForm />
    </div>

    <div v-if="task.error" class="error-box" role="alert">
      <div>
        <div class="strong">任务失败 · {{ task.error.code }}</div>
        <div>{{ task.error.message }}</div>
        <div v-if="task.error.stage" class="small">失败阶段：{{ stageText(task.error.stage) }}</div>
      </div>
    </div>

    <div v-if="taskStore.actionError" class="error-box" role="alert">{{ taskStore.actionError }}</div>

    <div v-if="taskStore.error && !task.error" class="error-box" role="alert">
      <div style="flex: 1">{{ taskStore.error }}</div>
      <button class="link-btn" type="button" @click="taskStore.reloadTask()">重试</button>
    </div>

    <div v-if="taskStore.events.length" class="tp-events-wrap">
      <div class="tp-events-head">
        <span class="small muted">过程事件 · {{ taskStore.events.length }} 条（SSE 实时推送，eventId 去重）</span>
        <button class="link-btn small" type="button" @click="showAllEvents = !showAllEvents">
          {{ showAllEvents ? '收起' : '展开全部' }}
        </button>
      </div>
      <ul class="tp-events scroll-thin" :class="{ expanded: showAllEvents }">
        <li v-for="event in visibleEvents" :key="event.eventId" :class="`evt-${event.eventType}`">
          <span class="evt-dot"></span>
          <span class="evt-label">{{ eventLabel(event.eventType) }}</span>
          <span class="evt-time">{{ formatTime(event.timestamp) }}</span>
        </li>
      </ul>
    </div>

    <details v-if="taskStore.unknownEvents.length || taskStore.diagnostics.length" class="diag">
      <summary>事件流诊断（未知事件 {{ taskStore.unknownEvents.length }} · 诊断 {{ taskStore.diagnostics.length }}）</summary>
      <ul>
        <li v-for="(item, idx) in taskStore.diagnostics.slice(-8)" :key="idx">{{ item }}</li>
        <li v-for="item in taskStore.unknownEvents" :key="item.eventId">未知事件 {{ item.eventType }}（{{ item.eventId }}）</li>
      </ul>
    </details>

    <div v-if="task.status === 'COMPLETED' && !taskStore.loadingResult" class="tp-done small">
      分析已完成 · 结果、候选点与图层已在右侧面板就绪
      <span v-if="task.finishedAt"> · 完成于 {{ formatTime(task.finishedAt) }}</span>
      <span v-if="task.startedAt && task.finishedAt">（耗时约 {{ formatDurationMs(new Date(task.finishedAt).getTime() - new Date(task.startedAt).getTime()) }}）</span>
    </div>
  </section>
  <div v-else-if="taskStore.loading" class="task-progress card loading-card"><span class="spinner"></span> 正在查询任务状态…</div>
  <div v-else-if="taskStore.error" class="error-box">
    <div style="flex: 1">{{ taskStore.error }}</div>
    <button class="link-btn" type="button" @click="taskStore.reloadTask()">重试</button>
  </div>
</template>

<style scoped>
.task-progress {
  flex: none;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  max-height: 38%;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: #cbd5e1 transparent;
}
.loading-card {
  flex-direction: row;
  align-items: center;
  color: var(--muted);
  font-size: 12px;
}
.tp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.tp-title-row {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}
.tp-stage {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tp-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 7px;
  font-size: 10.5px;
  color: var(--muted);
}
.indeterminate {
  height: 4px;
  border-radius: 99px;
  background: #dbeafe;
  overflow: hidden;
  position: relative;
}
.indeterminate i {
  position: absolute;
  inset: 0;
  width: 38%;
  border-radius: 99px;
  background: linear-gradient(90deg, #60a5fa, #2563eb);
  animation: slide 1.4s ease-in-out infinite;
}
@keyframes slide {
  0% {
    transform: translateX(-110%);
  }
  100% {
    transform: translateX(270%);
  }
}
.clarify-wrap {
  margin: 0 -3px;
}
.tp-events-wrap {
  border-top: 1px dashed var(--border);
  padding-top: 6px;
}
.tp-events-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 3px;
}
.tp-events {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 78px;
  overflow-y: auto;
  margin: 0;
  padding: 0;
}
.tp-events.expanded {
  max-height: 180px;
}
.tp-events li {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-2);
  line-height: 1.7;
}
.evt-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #60a5fa;
  flex: none;
}
.evt-task_completed .evt-dot {
  background: #22c55e;
}
.evt-task_failed .evt-dot {
  background: #ef4444;
}
.evt-task_cancelled .evt-dot {
  background: #94a3b8;
}
.evt-data_mode_fallback .evt-dot {
  background: #f59e0b;
}
.evt-clarification_required .evt-dot {
  background: #f59e0b;
}
.evt-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.evt-time {
  color: #94a3b8;
  font-size: 10px;
  font-family: var(--font-mono);
  flex: none;
}
.tp-done {
  color: #047857;
  background: var(--accent-soft);
  border: 1px solid #a7f3d0;
  border-radius: 7px;
  padding: 6px 8px;
  line-height: 1.5;
}
.diag summary {
  cursor: pointer;
  font-size: 10.5px;
  color: var(--muted);
}
.diag ul {
  margin: 4px 0 0 16px;
  padding: 0;
  font-size: 10.5px;
  color: var(--muted);
  line-height: 1.5;
}
</style>
