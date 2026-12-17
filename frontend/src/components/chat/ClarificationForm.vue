<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'

import type { ClarificationField } from '@/api/types'
import { useTaskStore } from '@/stores/task'

const taskStore = useTaskStore()
const answers = reactive<Record<string, any>>({})
const localError = ref<string | null>(null)
const submitting = ref(false)

const fields = computed<ClarificationField[]>(() => taskStore.task?.clarification?.fields ?? [])

const LABELS: Record<string, string> = {
  newFacilityCount: '建议新增药店数量',
  serviceThresholdMeters: '服务半径（米）',
}

function labelOf(field: ClarificationField): string {
  return LABELS[field.parameterName] ?? field.parameterName
}

watch(
  fields,
  (list) => {
    for (const key of Object.keys(answers)) delete answers[key]
    for (const field of list) {
      answers[field.parameterName] = field.suggestedValue ?? ''
    }
  },
  { immediate: true },
)

async function submit() {
  localError.value = null
  const payload: Record<string, any> = {}
  for (const field of fields.value) {
    const raw = answers[field.parameterName]
    if (raw === '' || raw === null || raw === undefined) {
      localError.value = `请填写「${labelOf(field)}」`
      return
    }
    const numeric = Number(raw)
    if (!Number.isFinite(numeric)) {
      localError.value = `「${labelOf(field)}」必须是数字`
      return
    }
    payload[field.parameterName] = numeric
  }
  if (Object.keys(payload).length === 0) return
  submitting.value = true
  try {
    await taskStore.submitClarification(payload)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <form v-if="fields.length" class="clarify card" @submit.prevent="submit">
    <div class="clarify-title">
      <span class="clarity-icon">?</span>
      需要你补充参数后继续原任务
    </div>
    <p class="clarify-message">{{ taskStore.task?.clarification?.message }}</p>
    <div v-for="field in fields" :key="field.parameterName" class="clarify-field">
      <label class="field">
        <span class="field-label">{{ labelOf(field) }} <span class="muted mono">{{ field.parameterName }}</span></span>
        <select v-if="field.allowedValues?.length" v-model="answers[field.parameterName]" class="select">
          <option v-for="value in field.allowedValues" :key="String(value)" :value="value">{{ value }}</option>
        </select>
        <input
          v-else
          v-model="answers[field.parameterName]"
          type="number"
          class="input"
          :min="field.minimum ?? undefined"
          :max="field.maximum ?? undefined"
          :placeholder="field.suggestedValue !== null && field.suggestedValue !== undefined ? `建议值 ${field.suggestedValue}` : '请输入数值'"
        />
      </label>
      <p class="field-hint">
        {{ field.question }}
        <template v-if="field.minimum !== null && field.minimum !== undefined"> · 允许范围 {{ field.minimum }}–{{ field.maximum }} {{ field.unit ?? '' }}</template>
      </p>
      <p class="clarify-reason">{{ field.reason }}</p>
    </div>
    <div v-if="localError || taskStore.actionError" class="error-box" role="alert">{{ localError || taskStore.actionError }}</div>
    <button class="btn btn-primary btn-block" type="submit" :disabled="submitting">
      <span v-if="submitting" class="spinner spinner-light"></span>
      {{ submitting ? '提交中…' : '提交澄清并继续任务' }}
    </button>
    <p class="field-hint">澄清答案来源记为 USER_EXPLICIT；通过校验后同一 taskId 会以 QUEUED 状态重新进入后台执行。</p>
  </form>
</template>

<style scoped>
.clarify {
  padding: 11px;
  border-color: #fcd34d;
  background: #fffdf5;
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: none;
}
.clarify-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  font-weight: 700;
  color: #92400e;
}
.clararity-icon,
.clarify-title > .clarity-icon {
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #f59e0b;
  color: #ffffff;
  font-size: 11px;
  font-weight: 800;
}
.clarify-message {
  font-size: 11.5px;
  color: #78350f;
  margin: 0;
}
.clarify-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.clarify-reason {
  margin: 0;
  font-size: 10.5px;
  color: #92400e;
  line-height: 1.45;
}
</style>
