import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'

import { useAgentStore, type AgentDraft } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'

function makeDraft(overrides: Partial<AgentDraft> = {}): AgentDraft {
  return {
    regionId: 'region-1',
    regionResolved: { regionId: 'region-1', name: '测试区域' } as never,
    regionIntent: null,
    regionError: null,
    parameters: {
      newFacilityCount: {
        value: 2,
        source: 'USER_EXPLICIT',
        userConfirmed: true,
        validationStatus: 'VALID',
        effectiveValue: 2,
        validationMessage: null,
      },
      serviceThresholdMeters: {
        value: 800,
        source: 'USER_EXPLICIT',
        userConfirmed: true,
        validationStatus: 'VALID',
        effectiveValue: 800,
        validationMessage: null,
      },
    },
    parameterCatalog: [
      { name: 'newFacilityCount', required: true, type: 'int', minimum: 0, maximum: 20, unit: '家' },
      { name: 'serviceThresholdMeters', required: true, type: 'number', minimum: 100, maximum: 5000, unit: '米' },
    ] as never,
    clarifications: [],
    lastPrompt: '分析覆盖，推荐 2 家，半径 800 米',
    startedTaskId: null,
    updatedAt: '2026-12-25T00:00:00Z',
    ...overrides,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('agent store 确认门禁 canConfirm', () => {
  function confirmedStore() {
    const store = useAgentStore()
    store.draft = makeDraft()
    store.confirmationToken = 'tok_confirm_1'
    return store
  }

  it('token、区域、参数全部就绪时允许确认', () => {
    expect(confirmedStore().canConfirm).toBe(true)
  })

  it('缺少确认 token 时不允许确认', () => {
    const store = confirmedStore()
    store.confirmationToken = null
    expect(store.canConfirm).toBe(false)
  })

  it('解析新草稿期间冻结旧确认', () => {
    const store = confirmedStore()
    store.parsing = true
    expect(store.canConfirm).toBe(false)
  })

  it('存在澄清字段或区域未解析时不允许确认', () => {
    const withClarification = confirmedStore()
    withClarification.draft = makeDraft({ clarifications: [{ parameterName: 'serviceThresholdMeters' } as never] })
    expect(withClarification.canConfirm).toBe(false)

    const withoutRegion = confirmedStore()
    withoutRegion.draft = makeDraft({ regionResolved: null, regionId: null })
    expect(withoutRegion.canConfirm).toBe(false)
  })

  it('任一参数无效或缺少有效值时不允许确认', () => {
    const store = confirmedStore()
    store.draft = makeDraft({
      parameters: {
        ...makeDraft().parameters,
        serviceThresholdMeters: {
          value: 800,
          source: 'USER_EXPLICIT',
          userConfirmed: true,
          validationStatus: 'INVALID',
          effectiveValue: null,
          validationMessage: '低于最小值',
        },
      },
    })
    expect(store.canConfirm).toBe(false)
  })
})

describe('agent store 显式参数修改 setParameter', () => {
  it('拒绝未知参数、空值、非数字、非整数与越界值并给出错误信息', () => {
    const store = useAgentStore()
    store.draft = makeDraft()

    expect(store.setParameter('unknownParam', 1)).toBe(false)
    expect(store.actionError).toContain('未知参数')

    expect(store.setParameter('newFacilityCount', '')).toBe(false)
    expect(store.actionError).toContain('不能为空')

    expect(store.setParameter('serviceThresholdMeters', 'abc')).toBe(false)
    expect(store.actionError).toContain('必须是数字')

    expect(store.setParameter('newFacilityCount', 1.5)).toBe(false)
    expect(store.actionError).toContain('必须是整数')

    expect(store.setParameter('serviceThresholdMeters', 50)).toBe(false)
    expect(store.actionError).toContain('不能小于')

    expect(store.setParameter('newFacilityCount', 99)).toBe(false)
    expect(store.actionError).toContain('不能大于')
  })

  it('有效修改写入 USER_EXPLICIT/VALID、清空对应澄清并使确认 token 失效', () => {
    const store = useAgentStore()
    const chat = useChatStore()
    store.draft = makeDraft({ clarifications: [{ parameterName: 'serviceThresholdMeters' } as never] })
    store.confirmationToken = 'tok_old'
    const beforeMessages = chat.messages.length
    const beforeVersion = store.draftVersion

    expect(store.setParameter('serviceThresholdMeters', '1200')).toBe(true)
    const next = store.draft as AgentDraft
    expect(next.parameters.serviceThresholdMeters).toMatchObject({
      value: 1200,
      source: 'USER_EXPLICIT',
      validationStatus: 'VALID',
      effectiveValue: 1200,
    })
    expect(next.clarifications).toEqual([])
    expect(store.confirmationToken).toBeNull()
    expect(store.draftVersion).toBe(beforeVersion + 1)
    expect(store.actionError).toBeNull()
    expect(chat.messages.length).toBe(beforeMessages + 1)
    expect(chat.messages.at(-1)?.content).toContain('参数已更新')
  })

  it('silent 模式不追加聊天提示；重复相同值直接返回 true 不再产生新版本', () => {
    const store = useAgentStore()
    const chat = useChatStore()
    store.draft = makeDraft()
    const beforeMessages = chat.messages.length

    expect(store.setParameter('newFacilityCount', 2, { silent: true })).toBe(true)
    expect(chat.messages.length).toBe(beforeMessages)

    const version = store.draftVersion
    expect(store.setParameter('newFacilityCount', 2)).toBe(true)
    expect(store.draftVersion).toBe(version)
  })
})

describe('agent store 上下文 buildContext', () => {
  it('跳过应用默认值并仅提交有效参数，携带澄清字段', () => {
    const store = useAgentStore()
    store.draft = makeDraft({
      clarifications: [{ parameterName: 'newFacilityCount' } as never],
      parameters: {
        newFacilityCount: {
          value: 2,
          source: 'APPLICATION_DEFAULT',
          userConfirmed: false,
          validationStatus: 'VALID',
          effectiveValue: 2,
          validationMessage: null,
        },
        serviceThresholdMeters: {
          value: 800,
          source: 'USER_EXPLICIT',
          userConfirmed: true,
          validationStatus: 'VALID',
          effectiveValue: 800,
          validationMessage: null,
        },
      },
    })
    expect(store.buildContext()).toEqual({
      regionId: 'region-1',
      parameters: { serviceThresholdMeters: { value: 800, source: 'USER_EXPLICIT' } },
      clarificationFields: ['newFacilityCount'],
    })
  })

  it('没有草稿时返回 null', () => {
    expect(useAgentStore().buildContext()).toBeNull()
  })
})
