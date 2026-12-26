<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'

import AgentClarificationCard from './AgentClarificationCard.vue'
import PendingDrawingCard from './PendingDrawingCard.vue'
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
  <section ref="listRef" class="chat-list scroll-thin" aria-label="分析记录">
    <div v-if="!chat.messages.length" class="chat-intro">
      <div class="ci-kicker">ANALYSIS BRIEF</div>
      <h2>从一个空间问题开始</h2>
      <p>说明区域、设施与范围。助手会生成可核对的区域与参数草稿，确认后才创建分析任务。</p>
    </div>
    <article
      v-for="message in chat.messages"
      :key="message.id"
      class="record"
      :class="[`role-${message.role}`, `kind-${message.kind}`]"
    >
      <template v-if="message.role !== 'system'">
        <header class="record-head">
          <span class="record-role">{{ message.role === 'user' ? '用户需求' : '空间顾问' }}</span>
          <span class="record-time">{{ new Date(message.timestamp).toLocaleTimeString('zh-CN', { hour12: false }) }}</span>
        </header>
        <div class="record-body pre-wrap">{{ message.content }}</div>
      </template>
      <div v-else class="record-system">{{ message.content }}</div>
    </article>

    <div v-if="agent.parsing || agent.starting" class="record role-assistant record-pending">
      <header class="record-head"><span class="record-role">空间顾问</span></header>
      <div class="record-body"><span class="spinner"></span> {{ agent.streamStage }}</div>
    </div>

    <RegionConfirmCard v-if="agent.draft?.regionResolved && !agent.pendingDrawingRegion" />
    <AgentClarificationCard v-if="agent.clarifications.length && !agent.pendingDrawingRegion" />
    <PendingDrawingCard />
  </section>
</template>

<style scoped>
.chat-list { flex: 1; min-height: 80px; overflow-y: auto; padding: 0 1px 12px; display: flex; flex-direction: column; }
.chat-intro { padding: 15px 2px 12px; border-bottom: 1px solid var(--border); margin-bottom: 4px; }
.ci-kicker { font-family: var(--font-mono); font-size: 8.5px; letter-spacing: 0.13em; color: var(--primary); }
.chat-intro h2 { margin-top: 5px; font-size: 17px; font-weight: 600; letter-spacing: -0.01em; color: var(--text); }
.chat-intro p { margin-top: 5px; font-size: 11px; line-height: 1.65; color: var(--muted); max-width: 280px; }
.record { padding: 10px 1px 11px; border-bottom: 1px solid var(--border); }
.record-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 4px; }
.record-role { font-size: 9px; font-weight: 700; letter-spacing: 0.09em; color: var(--primary); }
.role-user .record-role { color: var(--muted); }
.record-time { font-size: 9px; color: var(--muted); font-family: var(--font-mono); }
.record-body { font-size: 12px; line-height: 1.68; color: var(--text-2); word-break: break-word; }
.role-user .record-body { padding-left: 10px; border-left: 2px solid var(--border-strong); color: var(--text); }
.role-assistant .record-body { color: var(--text); }
.kind-info .record-body, .kind-region .record-body { color: var(--text-2); }
.kind-result .record-role { color: var(--accent); }
.kind-error .record-role { color: var(--danger); }
.kind-error .record-body { color: var(--danger); }
.kind-clarification .record-role { color: var(--warning); }
.record-pending .record-body { display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--muted); }
.record-system { font-size: 10px; color: var(--muted); padding: 2px 0; }
.record-system.kind-error { color: var(--danger); }
</style>
