import { defineStore } from 'pinia'
import { ref } from 'vue'

export type ChatRole = 'user' | 'assistant' | 'system'
export type ChatKind = 'normal' | 'info' | 'error' | 'result'

export interface ChatMessage {
  id: string
  role: ChatRole
  content: string
  kind: ChatKind
  timestamp: string
}

const WELCOME =
  '你好，我是城域智脑 CityDomain Brain。\n我会先解析分析区域，再理解你的需求并抽取参数；覆盖面积、候选点评分和组合优化全部由后端确定性 GIS 与 CP-SAT 计算，我只负责理解和解释。\n\n请先在左侧选择或绘制一个区域，然后用自然语言告诉我：要分析什么、希望新增几家药店、服务半径是多少。'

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

  function clear(): void {
    messages.value = [
      { id: 'welcome', role: 'assistant', content: WELCOME, kind: 'normal', timestamp: nowIso() },
    ]
  }

  return { messages, addUser, addAssistant, addSystem, addError, clear }
})
