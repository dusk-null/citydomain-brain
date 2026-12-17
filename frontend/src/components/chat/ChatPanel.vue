<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'

import AgentClarificationCard from './AgentClarificationCard.vue'
import AgentTaskCard from './AgentTaskCard.vue'
import RegionConfirmCard from './RegionConfirmCard.vue'

const chat = useChatStore()
const agent = useAgentStore()
const listRef = ref<HTMLElement | null>(null)

watch(
  () => [chat.messages.length, agent.draftVersion, agent.parsing, agent.starting, agent.streamStage],
  async () => {
    await nextTick()
    if (listRef.value) listRef.value.scrollTop = listRef.value.scrollHeight
  },
)
</script>

<template>
  <section ref="listRef" class="chat-list scroll-thin" aria-label="对话记录">
    <article v-for="message in chat.messages" :key="message.id" class="message" :class="[`role-${message.role}`, `kind-${message.kind}`]">
      <div v-if="message.role === 'assistant'" class="avatar avatar-ai" aria-hidden="true">智</div>
      <div v-if="message.role !== 'system'" class="bubble">
        <div class="bubble-role">
          {{ message.role === 'user' ? '你' : '城域智脑' }}
          <span class="muted">{{ new Date(message.timestamp).toLocaleTimeString('zh-CN', { hour12: false }) }}</span>
        </div>
        <div class="pre-wrap">{{ message.content }}</div>
      </div>
      <div v-else class="system-pill" :class="`system-${message.kind}`">{{ message.content }}</div>
    </article>

    <article v-if="agent.parsing || agent.starting" class="message role-assistant typing-row">
      <div class="avatar avatar-ai" aria-hidden="true">智</div>
      <div class="bubble typing-bubble"><span class="spinner"></span> {{ agent.streamStage }}<template v-if="!agent.starting">（未确认前不会创建任务）</template></div>
    </article>

    <RegionConfirmCard v-if="agent.draft?.regionResolved" />
    <AgentClarificationCard v-if="agent.clarifications.length" />
    <AgentTaskCard v-if="agent.latestTask" />
    <div v-if="agent.lastTurnAudit" class="turn-audit" data-testid="agent-turn-audit">
      <span class="ta-dot" aria-hidden="true"></span>
      <span>本轮审计 · {{ agent.lastTurnAudit.parseSource || '—' }}</span>
      <span v-if="agent.lastTurnAudit.llm?.model">· {{ agent.lastTurnAudit.llm.model }}</span>
      <span>· {{ Math.round(Number(agent.lastTurnAudit.budget?.elapsedMs ?? 0)) }} ms</span>
      <span>· {{ Number(agent.lastTurnAudit.budget?.tokenUsage?.total_tokens ?? 0) }} tokens</span>
      <span>· 上限 {{ agent.lastTurnAudit.budget?.maxElapsedSeconds ?? '—' }} s / {{ agent.lastTurnAudit.budget?.maxTokensPerTurn ?? '—' }} tokens</span>
    </div>
  </section>
</template>

<style scoped>
.chat-list {
  flex: 1;
  min-height: 60px;
  overflow-y: auto;
  padding: 4px 2px 10px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.message {
  display: flex;
  gap: 7px;
  align-items: flex-start;
  max-width: 100%;
}
.role-user {
  justify-content: flex-end;
}
.avatar {
  flex: 0 0 26px;
  width: 26px;
  height: 26px;
  border-radius: 8px;
  display: grid;
  place-items: center;
  font-size: 11px;
  font-weight: 700;
  margin-top: 2px;
}
.avatar-ai {
  background: linear-gradient(135deg, #2563eb, #0f766e);
  color: #ffffff;
}
.bubble {
  border-radius: 10px;
  padding: 8px 11px;
  font-size: 12.5px;
  line-height: 1.62;
  max-width: calc(100% - 36px);
  background: #ffffff;
  border: 1px solid var(--border);
  box-shadow: var(--shadow-sm);
  word-break: break-word;
}
.role-user .bubble {
  max-width: 88%;
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
}
.role-user .bubble-role {
  color: rgba(255, 255, 255, 0.78);
}
.role-user .bubble-role .muted {
  color: rgba(255, 255, 255, 0.62);
}
.bubble-role {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--muted);
  margin-bottom: 3px;
  letter-spacing: 0.02em;
}
.bubble-role .muted {
  font-weight: 400;
  font-size: 10px;
}
.kind-info .bubble {
  background: #f8fbff;
  border-color: #dbeafe;
}
.kind-result .bubble {
  background: #f6fef9;
  border-color: #bbf7d0;
}
.kind-error .bubble {
  background: var(--danger-soft);
  border-color: #fecaca;
  color: #991b1b;
}
.kind-region .bubble {
  background: #f5f9ff;
  border-color: #bfdbfe;
}
.kind-clarification .bubble {
  background: #fffdf5;
  border-color: #fde68a;
}
.typing-bubble {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #64748b;
  font-size: 11.5px;
}
.typing-row {
  margin-bottom: 2px;
}
.system-pill {
  margin: 0 auto;
  padding: 3px 10px;
  border-radius: 999px;
  background: #eef2f7;
  color: #64748b;
  font-size: 10.5px;
  max-width: 100%;
  word-break: break-all;
  text-align: center;
}
.system-error {
  background: #fef2f2;
  color: #b91c1c;
}
.turn-audit {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px 5px;
  padding: 4px 2px 2px;
  font-size: 9.5px;
  line-height: 1.45;
  color: #94a3b8;
}
.ta-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #34d399;
  flex: none;
}
</style>
