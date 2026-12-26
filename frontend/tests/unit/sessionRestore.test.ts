import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getAgentSessionHistory: vi.fn(),
  chatWithAgentStream: vi.fn(),
}))

vi.mock('@/api/agent', () => ({
  getAgentSessionHistory: mocks.getAgentSessionHistory,
  chatWithAgentStream: mocks.chatWithAgentStream,
}))

import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'

beforeEach(() => {
  setActivePinia(createPinia())
  mocks.getAgentSessionHistory.mockReset()
})

describe('刷新后会话恢复 restoreSessionHistory', () => {
  it('回填最近对话与最近一回合审计（含 L4 plan/replans）', async () => {
    mocks.getAgentSessionHistory.mockResolvedValue({
      sessionId: 'session_restore',
      hasSession: true,
      messages: [
        { role: 'user', content: '分析深圳市南山区药店覆盖' },
        { role: 'assistant', content: '已解析区域：深圳市南山区' },
      ],
      messageCount: 2,
      totalMessages: 2,
      truncated: false,
      latestTurnAudit: {
        turnId: 'turn_1',
        agentLoop: {
          traceVersion: 'agent_loop_v3.1.0',
          plan: {
            goal: '查看最近任务',
            steps: [{ step: 1, tool: 'list_recent_tasks', purpose: '列出任务', status: 'done' }],
          },
          replans: [{ afterStep: 1, failedTool: 'get_task_status', toStep: 2, toTool: 'list_recent_tasks' }],
          replanCount: 1,
        },
      },
      turnCount: 1,
      lastTaskId: null,
      updatedAt: '2026-12-26T00:00:00Z',
    })
    const agent = useAgentStore()
    const chat = useChatStore()
    await agent.restoreSessionHistory()
    expect(mocks.getAgentSessionHistory).toHaveBeenCalledWith(agent.sessionId)
    expect(chat.messages.map((item) => item.role)).toEqual(['user', 'assistant'])
    expect(chat.messages[0].content).toBe('分析深圳市南山区药店覆盖')
    expect(chat.messages[1].content).toBe('已解析区域：深圳市南山区')
    expect(agent.lastTurnAudit?.agentLoop?.plan?.goal).toBe('查看最近任务')
    expect(agent.lastTurnAudit?.agentLoop?.replans?.[0]?.toTool).toBe('list_recent_tasks')
  })

  it('无历史会话时保留欢迎消息且不报错', async () => {
    mocks.getAgentSessionHistory.mockResolvedValue({
      sessionId: 'session_empty',
      hasSession: false,
      messages: [],
      messageCount: 0,
      totalMessages: 0,
      truncated: false,
      latestTurnAudit: null,
      turnCount: 0,
      lastTaskId: null,
      updatedAt: null,
      chatSummary: null,
    })
    const agent = useAgentStore()
    const chat = useChatStore()
    await agent.restoreSessionHistory()
    expect(chat.messages).toHaveLength(1)
    expect(chat.messages[0].id).toBe('welcome')
    expect(agent.lastTurnAudit).toBeNull()
  })

  it('恢复接口失败时静默保持当前界面，不影响后续对话', async () => {
    mocks.getAgentSessionHistory.mockRejectedValue(new Error('network'))
    const agent = useAgentStore()
    const chat = useChatStore()
    await expect(agent.restoreSessionHistory()).resolves.toBeUndefined()
    expect(chat.messages[0].id).toBe('welcome')
    expect(agent.lastTurnAudit).toBeNull()
  })

  it('正在解析/启动新回合时不触发恢复', async () => {
    const agent = useAgentStore()
    agent.parsing = true
    await agent.restoreSessionHistory()
    expect(mocks.getAgentSessionHistory).not.toHaveBeenCalled()
  })
})
