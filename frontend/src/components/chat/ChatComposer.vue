<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import { useStartAnalysis } from '@/composables/useStartAnalysis'
import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'

const agent = useAgentStore()
const chat = useChatStore()
const { start } = useStartAnalysis()
const router = useRouter()

const prompt = ref('')

const sendDisabled = computed(() => agent.parsing || agent.starting || !prompt.value.trim())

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
    if (agent.pendingDrawingRegion) {
      // Drawing only creates a pending region. This explicit confirmation is the
      // first point where the draft is prepared and analysis may be created.
      const taskId = await agent.confirmPendingDrawing()
      if (taskId) await router.push({ name: 'task', params: { taskId } })
      return
    }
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
      <button
        class="btn send-btn"
        type="button"
        :disabled="sendDisabled"
        :title="agent.parsing ? 'Agent 正在解析…' : '发送并解析区域与参数（Enter 发送，Shift+Enter 换行）'"
        data-testid="send-prompt"
        @click="send"
      >
        <span v-if="agent.parsing" class="spinner"></span>
        <svg v-else viewBox="0 0 20 20" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m3 10 13-6-4 13-2.6-5.4L3 10Z" stroke-linejoin="round" /></svg>
        {{ agent.parsing ? '解析中…' : '发送' }}
      </button>
    </div>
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
