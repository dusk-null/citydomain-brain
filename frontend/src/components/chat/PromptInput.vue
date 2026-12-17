<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import { apiErrorMessage } from '@/api/http'
import { createAnalysis } from '@/api/tasks'
import type { CreateAnalysisPayload, DataMode } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'

const emit = defineEmits<{ (e: 'created', taskId: string): void }>()

const router = useRouter()
const chat = useChatStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()

const envMode = import.meta.env.VITE_DEFAULT_DATA_MODE
const defaultMode: DataMode = envMode === 'MOCK' || envMode === 'AUTO' ? envMode : 'REAL'

const prompt = ref('分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米')
const dataMode = ref<DataMode>(defaultMode)
const showAdvanced = ref(false)
const explicitCount = ref<number | null>(null)
const explicitThreshold = ref<number | null>(null)
const creating = ref(false)
const error = ref<string | null>(null)

const quickPrompts = [
  { label: '推荐 3 家药店', text: '分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米' },
  { label: '只分析现状（触发澄清）', text: '请分析当前药店的覆盖现状' },
  { label: 'What-if 1 / 2 / 3 家', text: '请分析当前药店覆盖情况，比较新增 1、2、3 家药店的方案，服务半径 800 米' },
  { label: '阈值 1.2 公里', text: '请分析当前药店覆盖情况，并推荐 2 家药店，服务半径 1.2 公里' },
]

const blockedReason = computed(() => {
  if (!regionStore.current) return '请先选择或绘制一个分析区域'
  if (creating.value) return '正在创建任务…'
  if (taskStore.isActive) return '当前任务仍在执行，请等待完成或取消后再创建新任务'
  return ''
})

const dataModeHint = computed(() => {
  if (dataMode.value === 'MOCK') return '显式模拟数据：所有空间数据由程序生成并全链路标注 MOCK，仅用于演示。'
  if (dataMode.value === 'AUTO') return '优先真实数据；仅当后端配置 ALLOW_AUTO_MOCK_FALLBACK=true 时允许整批降级为 MOCK 并披露。'
  return '只使用真实数据源；获取失败会明确失败，绝不静默改用 MOCK。'
})

function useQuick(text: string) {
  prompt.value = text
}

async function submit() {
  error.value = null
  if (!regionStore.current) {
    error.value = '请先选择或绘制一个分析区域'
    return
  }
  if (creating.value || taskStore.isActive) return
  const trimmed = prompt.value.trim()
  const analysisConfig: CreateAnalysisPayload['analysisConfig'] = {}
  if (showAdvanced.value) {
    if (explicitCount.value !== null && explicitCount.value !== undefined && String(explicitCount.value) !== '') {
      analysisConfig.newFacilityCount = { value: Number(explicitCount.value), source: 'USER_EXPLICIT', userConfirmed: true }
    }
    if (explicitThreshold.value !== null && explicitThreshold.value !== undefined && String(explicitThreshold.value) !== '') {
      analysisConfig.serviceThresholdMeters = { value: Number(explicitThreshold.value), source: 'USER_EXPLICIT', userConfirmed: true }
    }
  }
  const payload: CreateAnalysisPayload = {
    region: { regionId: regionStore.current.regionId },
    applicationType: 'PHARMACY',
    userPrompt: trimmed,
    dataMode: dataMode.value,
  }
  if (Object.keys(analysisConfig).length > 0) payload.analysisConfig = analysisConfig
  creating.value = true
  chat.addUser(trimmed || '（未填写自然语言需求）')
  try {
    const created = await createAnalysis(payload)
    chat.addSystem(`任务已创建并进入后台队列：${created.taskId} · 请求数据模式 ${created.requestedDataMode}`)
    emit('created', created.taskId)
    await router.push({ name: 'task', params: { taskId: created.taskId } })
  } catch (err) {
    error.value = apiErrorMessage(err)
    chat.addError(`创建分析任务失败：${error.value}`)
  } finally {
    creating.value = false
  }
}

function onKeydown(event: KeyboardEvent) {
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault()
    void submit()
  }
}
</script>

<template>
  <section class="prompt-card card">
    <div class="prompt-head">
      <div class="section-title"><span class="step">2</span> 描述分析需求</div>
      <button class="link-btn small" type="button" @click="showAdvanced = !showAdvanced">
        {{ showAdvanced ? '收起显式参数' : '显式参数（可选覆盖）' }}
      </button>
    </div>

    <div class="quick-chips">
      <button v-for="item in quickPrompts" :key="item.label" type="button" class="chip" @click="useQuick(item.text)">
        {{ item.label }}
      </button>
    </div>

    <textarea
      v-model="prompt"
      class="textarea prompt-textarea"
      rows="3"
      maxlength="4000"
      placeholder="例如：分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米。未提供新增数量时系统会要求澄清。"
      @keydown="onKeydown"
    ></textarea>

    <div v-if="showAdvanced" class="advanced-box">
      <div class="field-row">
        <label class="field">
          <span class="field-label">新增药店数量 <span class="muted">（1–12）</span></span>
          <input v-model.number="explicitCount" type="number" min="1" max="12" class="input input-sm" placeholder="留空则解析提示词/默认值" />
        </label>
        <label class="field">
          <span class="field-label">服务半径（米）</span>
          <input v-model.number="explicitThreshold" type="number" min="100" max="5000" class="input input-sm" placeholder="留空则解析提示词/默认 800" />
        </label>
      </div>
      <p class="field-hint">显式参数来源为 USER_EXPLICIT，优先级最高；非法值会被后端拒绝，不会被默认值静默覆盖。</p>
    </div>

    <div class="prompt-row">
      <label class="mode-field">
        <span class="field-label">数据模式</span>
        <select v-model="dataMode" class="select input-sm">
          <option value="REAL">REAL · 真实数据</option>
          <option value="MOCK">MOCK · 模拟演示</option>
          <option value="AUTO">AUTO · 优先真实</option>
        </select>
      </label>
      <button class="btn btn-primary send-btn" type="button" :disabled="!!blockedReason" :title="blockedReason || 'Ctrl + Enter'" @click="submit">
        <span v-if="creating" class="spinner spinner-light"></span>
        <svg v-else viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8"><path d="m3 10 13-6-4 13-2.6-5.4L3 10Z" stroke-linejoin="round" /></svg>
        {{ creating ? '创建中…' : '开始分析' }}
      </button>
    </div>
    <p class="mode-hint" :class="{ 'mode-mock': dataMode === 'MOCK', 'mode-auto': dataMode === 'AUTO' }">{{ dataModeHint }}</p>
    <p v-if="blockedReason && !creating" class="blocked-hint">{{ blockedReason }}</p>
    <div v-if="error" class="error-box" role="alert">{{ error }}</div>
  </section>
</template>

<style scoped>
.prompt-card {
  flex: none;
  padding: 11px 12px 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: #ffffff;
}
.prompt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.quick-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.chip {
  border: 1px solid var(--border);
  background: #f8fafc;
  color: #475569;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  padding: 3px 8px;
  line-height: 1.4;
  transition: all 0.15s ease;
}
.chip:hover {
  border-color: #93c5fd;
  color: var(--primary-600);
  background: var(--primary-soft);
}
.prompt-textarea {
  min-height: 66px;
  font-size: 12.5px;
  resize: none;
}
.advanced-box {
  background: var(--panel-soft);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.prompt-row {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}
.mode-field {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.send-btn {
  height: 30px;
  padding: 0 16px;
  flex: none;
}
.mode-hint {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.45;
  color: var(--muted);
}
.mode-hint.mode-mock {
  color: #9a3412;
}
.mode-hint.mode-auto {
  color: #92400e;
}
.blocked-hint {
  margin: 0;
  font-size: 10.5px;
  color: #b45309;
}
</style>
