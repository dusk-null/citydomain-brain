<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import { useStartAnalysis } from '@/composables/useStartAnalysis'
import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'
import { useTaskStore } from '@/stores/task'

const agent = useAgentStore()
const chat = useChatStore()
const taskStore = useTaskStore()
const { start } = useStartAnalysis()
const router = useRouter()

const prompt = ref('')

const quickPrompts = [
  { label: '推荐 3 家药店', text: '分析当前区域药店覆盖情况，推荐 3 家药店，服务半径 800 米' },
  { label: '只分析现状', text: '只分析现状，不推荐新增药店' },
  { label: 'What-if 1 / 2 / 3 家', text: '分析当前区域药店覆盖情况，比较新增 1、2、3 家药店的方案，服务半径 800 米' },
  { label: '阈值 1.2 公里', text: '分析当前区域药店覆盖情况，推荐 2 家药店，服务半径 1.2 公里' },
]

const sendDisabled = computed(() => agent.parsing || agent.starting || !prompt.value.trim())
const startDisabled = computed(() => !agent.canConfirm || agent.parsing || agent.starting || taskStore.isActive)

const dataModeHint = computed(() => {
  if (agent.dataMode === 'MOCK') return '显式模拟数据：所有空间数据由程序生成并全链路标注 MOCK，仅用于演示。'
  if (agent.dataMode === 'AUTO') return '优先真实数据；仅当后端配置允许时才整批降级为 MOCK 并披露。'
  return 'REAL：只使用真实数据；获取失败会明确失败，绝不静默改用 MOCK。'
})

const startTitle = computed(() => {
  if (taskStore.isActive) return '当前任务仍在执行，请等待完成或取消后再开始新的分析'
  if (agent.starting) return '正在创建任务…'
  if (!agent.draft) return '先通过对话解析区域与参数，或在地图上用矩形 / 多边形圈选区域'
  if (!agent.draft.regionResolved) return '还需要解析区域：请在对话中补充地点，或在地图上圈选区域'
  if (!agent.canConfirm) {
    return agent.needsClarification ? '还需要在对话中补充缺失参数，完成后才能开始' : '参数尚未就绪，请先补充或修改'
  }
  return '按当前确认的区域与参数创建分析任务'
})

function useQuick(text: string): void {
  prompt.value = text
}

function isStartCommand(text: string): boolean {
  const compact = text
    .trim()
    .toLowerCase()
    .replace(/[\s,，。.!！?？]/g, '')
  return [
    '开始分析',
    '开始',
    '开始执行',
    '开始吧',
    '确认',
    '确认分析',
    '确认并开始',
    '可以开始',
    '执行',
    '运行',
    'start',
    'run',
  ].includes(compact)
}

async function send(): Promise<void> {
  const text = prompt.value.trim()
  if (!text || agent.parsing || agent.starting) return
  if (isStartCommand(text)) {
    prompt.value = ''
    chat.addUser(text)
    if (!agent.draft?.regionResolved) {
      chat.addAssistant('还没有可确认的分析区域。请先告诉我要分析的区域，例如“南山区”“深圳大学附近 3 公里”，或先在地图上绘制区域。', 'info')
      return
    }
    if (!agent.canConfirm) {
      chat.addAssistant('还不能开始分析：请先补充区域确认卡 / 澄清卡中标出的缺失或待确认参数。', 'clarification')
      return
    }
    await start()
    return
  }
  const ok = await agent.parsePrompt(text)
  if (ok) {
    prompt.value = ''
    // 阶段 17：后端对未指定新增数量的分析请求自动评估并已创建任务 → 自动进入任务页（无需手动确认）
    const autoTaskId = agent.draft?.startedTaskId
    if (autoTaskId) {
      await router.push({ name: 'task', params: { taskId: autoTaskId } })
    }
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return
  // Enter 发送；Shift+Enter 换行；Ctrl/Cmd+Enter 也发送（兼容旧提示）
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    void send()
  }
}
</script>

<template>
  <section class="composer-card card" aria-label="对话输入与分析确认">
    <div class="quick-chips" aria-label="快捷提示词">
      <button v-for="item in quickPrompts" :key="item.label" type="button" class="chip" :title="item.text" @click="useQuick(item.text)">
        {{ item.label }}
      </button>
    </div>

    <textarea
      v-model="prompt"
      class="textarea prompt-textarea"
      rows="2"
      maxlength="4000"
      aria-label="用自然语言描述区域和分析需求"
      placeholder="例如：分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米；或：在深圳大学附近 3 公里内分析药店覆盖"
      :disabled="agent.parsing || agent.starting"
      @keydown="onKeydown"
    ></textarea>

    <div class="prompt-row">
      <label class="mode-field">
        <span class="sr-only">数据模式</span>
        <select v-model="agent.dataMode" class="select input-sm mode-select" aria-label="数据模式" title="数据模式">
          <option value="REAL">REAL · 真实数据</option>
          <option value="MOCK">MOCK · 模拟演示</option>
          <option value="AUTO">AUTO · 优先真实</option>
        </select>
      </label>
      <button
        class="btn send-btn"
        type="button"
        :disabled="sendDisabled"
        :title="agent.parsing ? 'Agent 正在解析…' : '发送并解析区域与参数（Enter 发送，Shift+Enter 换行）；不会直接创建任务'"
        data-testid="send-prompt"
        @click="send"
      >
        <span v-if="agent.parsing" class="spinner"></span>
        <svg v-else viewBox="0 0 20 20" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m3 10 13-6-4 13-2.6-5.4L3 10Z" stroke-linejoin="round" /></svg>
        {{ agent.parsing ? '解析中…' : '发送' }}
      </button>
      <button
        class="btn btn-primary start-btn"
        type="button"
        :disabled="startDisabled"
        :title="startTitle"
        data-testid="start-analysis"
        @click="start"
      >
        <span v-if="agent.starting" class="spinner spinner-light"></span>
        {{ agent.starting ? '创建中…' : '开始分析' }}
      </button>
    </div>

    <p class="mode-hint" :class="{ 'mode-mock': agent.dataMode === 'MOCK', 'mode-auto': agent.dataMode === 'AUTO' }">{{ dataModeHint }}</p>
    <p class="flow-hint">Enter 发送，Shift+Enter 换行。发送只做「解析区域 + 地图定位 + 参数回显」；点击「开始分析」或回复“开始分析”确认后才创建任务。</p>
    <div v-if="agent.error" class="error-box" role="alert">{{ agent.error }}</div>
    <div v-else-if="agent.actionError" class="error-box" role="alert">{{ agent.actionError }}</div>
  </section>
</template>

<style scoped>
.composer-card {
  flex: none;
  padding: 9px 10px 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  background: #ffffff;
}
.quick-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.chip {
  border: 1px solid var(--border);
  background: #f8fafc;
  color: #475569;
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  padding: 2px 7px;
  line-height: 1.5;
  transition: all 0.15s ease;
}
.chip:hover {
  border-color: #93c5fd;
  color: var(--primary-600);
  background: var(--primary-soft);
}
.prompt-textarea {
  min-height: 54px;
  font-size: 12.5px;
  line-height: 1.55;
  resize: none;
}
.prompt-row {
  display: flex;
  align-items: center;
  gap: 5px;
}
.mode-field {
  flex: 1;
  min-width: 0;
}
.mode-select {
  width: 100%;
  height: 30px;
  padding: 0 4px;
  font-size: 10.5px;
}
.send-btn,
.start-btn {
  height: 30px;
  padding: 0 10px;
  font-size: 11.5px;
  flex: none;
  gap: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
}
.start-btn {
  padding: 0 12px;
}
.mode-hint,
.flow-hint {
  margin: 0;
  font-size: 10px;
  line-height: 1.45;
  color: var(--muted);
}
.flow-hint {
  color: #64748b;
}
.mode-hint.mode-mock {
  color: #9a3412;
}
.mode-hint.mode-auto {
  color: #92400e;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
</style>
