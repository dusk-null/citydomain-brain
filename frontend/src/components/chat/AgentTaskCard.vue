<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'

import { useAgentStore } from '@/stores/agent'
import { useTaskStore } from '@/stores/task'

const agent = useAgentStore()
const taskStore = useTaskStore()

const task = computed(() => agent.latestTask)
const liveTask = computed(() => (task.value && taskStore.taskId === task.value.taskId ? taskStore.task : null))
const plan = computed(() => agent.lastCapabilityPlan)
const planDelegated = computed<string[]>(() => (Array.isArray(plan.value?.delegatedSkills) ? plan.value.delegatedSkills : []))
const planSkipped = computed<string[]>(() => (Array.isArray(plan.value?.skippedSkills) ? plan.value.skippedSkills : []))
const planTotal = computed(() => (plan.value?.toolPlan ? plan.value.toolPlan.length : 0))
const planRegistry = computed<number>(() =>
  (plan.value?.toolPlan ?? []).filter((item: Record<string, any>) => item.execution === 'task_executor_registry').length,
)
const planEquivalent = computed(() => Math.max(0, planDelegated.value.length - planRegistry.value))
const status = computed(() => liveTask.value?.status ?? task.value?.status ?? 'QUEUED')
const effectiveMode = computed(() => liveTask.value?.effectiveDataMode ?? task.value?.requestedDataMode ?? '')
const statusText: Record<string, string> = {
  QUEUED: '排队中',
  RUNNING: '执行中',
  WAITING_CLARIFICATION: '等待澄清',
  COMPLETED: '已完成',
  FAILED: '失败',
  CANCELLED: '已取消',
}
const timeText = computed(() => {
  const raw = task.value?.createdAt
  if (!raw) return ''
  const date = new Date(raw)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleTimeString('zh-CN', { hour12: false })
})
function badgeClass(value: string): string {
  if (value === 'COMPLETED') return 'badge-green'
  if (value === 'FAILED') return 'badge-red'
  if (value === 'WAITING_CLARIFICATION') return 'badge-amber'
  if (value === 'CANCELLED') return 'badge-gray'
  return 'badge-blue'
}
</script>

<template>
  <article v-if="task" class="task-card" aria-label="分析任务卡" data-testid="agent-task-card">
    <header class="tc-head">
      <div class="tc-title">
        <span class="tc-icon" aria-hidden="true">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 15V9m4 6V4m4 11v-7m4 7V6" stroke-linecap="round" /></svg>
        </span>
        分析任务已创建
      </div>
      <span class="badge" :class="badgeClass(status)">{{ statusText[status] ?? status }}</span>
    </header>
    <div class="tc-id-row">
      <span class="mono tc-id" :title="task.taskId">{{ task.taskId }}</span>
      <span class="tc-meta">请求 {{ task.requestedDataMode }}<template v-if="effectiveMode && effectiveMode !== task.requestedDataMode"> → 生效 {{ effectiveMode }}</template></span>
    </div>
    <p class="tc-note">
      已由白名单工具 task.create_analysis 创建异步任务<template v-if="timeText">（{{ timeText }}）</template>；阶段进度由任务 SSE 推送，结果就绪后右侧面板会自动加载。
    </p>
    <p v-if="plan && planTotal" class="tc-note tc-plan" data-testid="agent-tool-plan" :title="plan.delegatedSkills?.join(' → ')">
      Registry 工具计划 {{ planTotal }} 步：task.create_analysis 对话执行<template v-if="planRegistry">；{{ planRegistry }} 项由 TaskExecutor 节点经 Registry 执行</template>；{{ planEquivalent }} 项由 TaskExecutor 等价执行<template v-if="planSkipped.length">；仅现状跳过 {{ planSkipped.length }} 项（候选 / MCLP）</template>。
    </p>
    <RouterLink class="btn btn-sm tc-link" :to="{ name: 'task', params: { taskId: task.taskId } }">查看任务进度</RouterLink>
  </article>
</template>

<style scoped>
.task-card {
  margin-left: 33px;
  max-width: calc(100% - 33px);
  border: 1px solid #a7f3d0;
  border-radius: 11px;
  background: linear-gradient(135deg, #f6fef9 0%, #ffffff 72%);
  box-shadow: var(--shadow-sm);
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.tc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.tc-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  font-weight: 800;
  color: #047857;
}
.tc-icon {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  background: #d1fae5;
  color: #047857;
}
.tc-id-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
}
.tc-id {
  font-size: 11px;
  font-weight: 700;
  color: #0f172a;
  word-break: break-all;
}
.tc-meta {
  font-size: 10px;
  color: #64748b;
}
.tc-note {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.5;
  color: #64748b;
}
.tc-link {
  align-self: flex-start;
  height: 25px;
  padding: 0 9px;
  font-size: 10.5px;
  display: inline-flex;
  align-items: center;
  text-decoration: none;
}
</style>
