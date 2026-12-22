<script setup lang="ts">
import { reactive, watch } from 'vue'

import type { AgentParameterCatalogItem } from '@/api/agent'
import { useAgentStore } from '@/stores/agent'

const agent = useAgentStore()
const answers = reactive<Record<string, string>>({})

watch(
  () => agent.clarifications.map((field) => `${field.parameterName}:${field.question}`).join('|'),
  () => {
    for (const field of agent.clarifications) {
      const suggested = field.suggestedValue
      answers[field.parameterName] = suggested === null || suggested === undefined ? '' : String(suggested)
    }
  },
  { immediate: true },
)

function specFor(name: string): AgentParameterCatalogItem | undefined {
  return agent.draft?.parameterCatalog.find((item) => item.name === name)
}

function labelFor(name: string): string {
  if (name === 'newFacilityCount') return '优化预算：新增药店数量（k）'
  if (name === 'serviceThresholdMeters') return '药店服务半径（米）'
  return name
}

function placeholderFor(name: string): string {
  if (name === 'newFacilityCount') return '0–12，0 表示只分析现状'
  if (name === 'serviceThresholdMeters') return '100–5000 米'
  return ''
}

async function submit(): Promise<void> {
  const values: Record<string, unknown> = {}
  for (const field of agent.clarifications) {
    const raw = answers[field.parameterName]
    if (raw === '' || raw === null || raw === undefined) continue
    values[field.parameterName] = Number(raw)
  }
  if (Object.keys(values).length === 0) return
  await agent.answerClarifications(values)
}

async function onlyCoverage(): Promise<void> {
  await agent.answerClarifications({ newFacilityCount: 0 })
}
</script>

<template>
  <article v-if="agent.clarifications.length" class="clarify-card" aria-label="待补充参数澄清卡" data-testid="agent-clarify-card">
    <header class="ac-head">
      <span class="ac-badge">需要补充</span>
      <span class="ac-title">Agent 不会猜测缺失参数</span>
    </header>
    <p class="ac-lead">请直接在卡片里补充，或在输入框用自然语言回复。补充后仍由后端校验，非法值不会被默认值静默覆盖。</p>
    <div v-for="field in agent.clarifications" :key="field.parameterName" class="ac-field">
      <label class="ac-label" :for="`ac-${field.parameterName}`">
        {{ labelFor(field.parameterName) }}
        <span v-if="specFor(field.parameterName)" class="ac-range">
          {{ specFor(field.parameterName)?.minimum ?? field.minimum ?? 0 }}–{{ specFor(field.parameterName)?.maximum ?? field.maximum ?? '' }}
          {{ specFor(field.parameterName)?.unit ?? field.unit ?? '' }}
        </span>
      </label>
      <p class="ac-question">{{ field.question }}</p>
      <div class="ac-input-row">
        <input
          :id="`ac-${field.parameterName}`"
          v-model="answers[field.parameterName]"
          type="number"
          class="input input-sm ac-input"
          :min="field.minimum ?? specFor(field.parameterName)?.minimum ?? undefined"
          :max="field.maximum ?? specFor(field.parameterName)?.maximum ?? undefined"
          :placeholder="placeholderFor(field.parameterName)"
          :data-testid="`clarify-input-${field.parameterName}`"
          @keyup.enter="submit"
        />
        <button class="btn btn-primary btn-sm" type="button" :data-testid="`clarify-submit-${field.parameterName}`" @click="submit">
          确认补充
        </button>
        <button
          v-if="field.parameterName === 'newFacilityCount'"
          class="btn btn-ghost btn-sm"
          type="button"
          data-testid="clarify-coverage-only"
          @click="onlyCoverage"
        >
          只分析现状（0 家）
        </button>
      </div>
    </div>
  </article>
</template>

<style scoped>
.clarify-card {
  margin-left: 33px;
  border: 1px solid #fcd34d;
  border-radius: 11px;
  background: #fffdf5;
  box-shadow: var(--shadow-sm);
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-width: calc(100% - 33px);
}
.ac-head {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ac-badge {
  border-radius: 999px;
  background: #fef3c7;
  color: #92400e;
  font-size: 9.5px;
  font-weight: 700;
  padding: 2px 7px;
}
.ac-title {
  font-size: 11.5px;
  font-weight: 700;
  color: #78350f;
}
.ac-lead {
  margin: 0;
  font-size: 10.5px;
  line-height: 1.5;
  color: #78716c;
}
.ac-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  border-top: 1px dashed #fde68a;
  padding-top: 6px;
}
.ac-label {
  font-size: 11px;
  font-weight: 700;
  color: #78350f;
}
.ac-range {
  font-size: 9.5px;
  font-weight: 500;
  color: #a16207;
  margin-left: 4px;
}
.ac-question {
  margin: 0;
  font-size: 10px;
  line-height: 1.5;
  color: #78716c;
  word-break: break-word;
}
.ac-input-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.ac-input {
  width: 92px;
  height: 26px;
  font-size: 11px;
  flex: none;
}
.ac-input-row .btn {
  height: 26px;
  padding: 0 8px;
  font-size: 10.5px;
  white-space: nowrap;
}
</style>
