import { defineStore } from 'pinia'
import { ref } from 'vue'

export type ChatRole = 'user' | 'assistant' | 'system'
export type ChatKind = 'normal' | 'info' | 'error' | 'result' | 'region' | 'clarification'

export interface ChatMessage {
  id: string
  role: ChatRole
  content: string
  kind: ChatKind
  timestamp: string
}

const WELCOME =
  '你好，我是城域智脑 CityDomain Brain。\n直接告诉我：分析哪个区域、想看药店覆盖还是推荐选址、推荐几家、服务半径是多少。例如：“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”或“在深圳大学附近 3 公里内分析药店覆盖”。\n\n我会先从对话中解析区域并在地图上定位、回显参数；你可以补充或修改，点击「开始分析」或回复“开始分析”确认后才会创建任务。覆盖、候选评分与优化全部由后端确定性 GIS / CP-SAT 计算，我只负责理解与解释。'

function nowIso(): string {
  return new Date().toISOString()
}

export const useChatStore = defineStore('chat', () => {
  const messages = ref<ChatMessage[]>([
    { id: 'welcome', role: 'assistant', content: WELCOME, kind: 'normal', timestamp: nowIso() },
  ])
  let sequence = 0

  function push(role: ChatRole, content: string, kind: ChatKind = 'normal'): void {
    sequence += 1
    messages.value.push({ id: `m_${Date.now()}_${sequence}`, role, content, kind, timestamp: nowIso() })
  }

  function addUser(content: string): void {
    push('user', content, 'normal')
  }

  function addAssistant(content: string, kind: ChatKind = 'normal'): void {
    push('assistant', content, kind)
  }

  function addSystem(content: string, kind: ChatKind = 'info'): void {
    push('system', content, kind)
  }

  function addError(content: string): void {
    push('assistant', content, 'error')
  }

  /** 刷新后回填服务端保存的最近对话；无历史时保持欢迎消息。 */
  function restore(history: Array<{ role: string; content: string }>): void {
    const now = nowIso()
    const restored: ChatMessage[] = []
    for (const item of history ?? []) {
      if (!item || typeof item.content !== 'string' || !item.content.trim()) continue
      if (item.role !== 'user' && item.role !== 'assistant' && item.role !== 'system') continue
      sequence += 1
      restored.push({
        id: `restored_${sequence}`,
        role: item.role,
        content: item.content,
        kind: item.role === 'system' ? 'info' : 'normal',
        timestamp: now,
      })
    }
    messages.value = restored.length
      ? restored
      : [{ id: 'welcome', role: 'assistant', content: WELCOME, kind: 'normal', timestamp: now }]
  }

  function clear(): void {
    messages.value = [
      { id: 'welcome', role: 'assistant', content: WELCOME, kind: 'normal', timestamp: nowIso() },
    ]
  }

  return { messages, addUser, addAssistant, addSystem, addError, restore, clear }
})
