<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import { useAgentStore } from '@/stores/agent'

import RegionSelector from './RegionSelector.vue'

const emit = defineEmits<{ (e: 'focus-map'): void }>()

const agent = useAgentStore()
const countInput = ref<HTMLInputElement | null>(null)
const radiusInput = ref<HTMLInputElement | null>(null)
const modeSelect = ref<HTMLSelectElement | null>(null)
const regionSection = ref<HTMLElement | null>(null)
const countValue = ref<number | string>('')
const radiusValue = ref<number | string>('')

function syncCount(): void {
  const value = agent.draft?.parameters.newFacilityCount?.effectiveValue
  countValue.value = value === null || value === undefined ? '' : Number(value)
}

function syncRadius(): void {
  const value = agent.draft?.parameters.serviceThresholdMeters?.effectiveValue
  radiusValue.value = value === null || value === undefined ? '' : Number(value)
}

watch(() => agent.draft?.parameters.newFacilityCount?.effectiveValue, syncCount, { immediate: true })
watch(() => agent.draft?.parameters.serviceThresholdMeters?.effectiveValue, syncRadius, { immediate: true })

function commitCount(): void {
  const raw = countValue.value
  if (raw === '' || raw === null || raw === undefined) {
    syncCount()
    return
  }
  const ok = agent.setParameter('newFacilityCount', Number(raw))
  if (!ok) syncCount()
}

function commitRadius(): void {
  const raw = radiusValue.value
  if (raw === '' || raw === null || raw === undefined) {
    syncRadius()
    return
  }
  const ok = agent.setParameter('serviceThresholdMeters', Number(raw))
  if (!ok) syncRadius()
}

async function focusRequested(): Promise<void> {
  await nextTick()
  const focus = agent.settingsFocus
  if (focus === 'count') {
    countInput.value?.focus()
    countInput.value?.select()
  } else if (focus === 'radius') {
    radiusInput.value?.focus()
    radiusInput.value?.select()
  } else if (focus === 'mode') {
    modeSelect.value?.focus()
  } else if (focus === 'region') {
    regionSection.value?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
    const first = regionSection.value?.querySelector('input, select, button') as HTMLElement | null
    first?.focus({ preventScroll: true })
  }
}

watch(
  () => agent.settingsRequest,
  () => {
    if (agent.settingsOpen) void focusRequested()
  },
)
</script>

<template>
  <section class="precise-drawer card" aria-label="精确设置抽屉">
    <button class="drawer-head" type="button" :aria-expanded="agent.settingsOpen" data-testid="precise-toggle" @click="agent.toggleSettings()">
      <span class="drawer-icon" aria-hidden="true">
        <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M10 3v3M10 14v3M3 10h3M14 10h3M5.05 5.05l2.12 2.12M12.83 12.83l2.12 2.12M14.95 5.05l-2.12 2.12M7.17 12.83l-2.12 2.12" /><circle cx="10" cy="10" r="2.5" /></svg>
      </span>
      <span class="drawer-title">精确设置</span>
      <span class="drawer-tag">高级入口</span>
      <span class="drawer-sub">区域 · 半径 · 新增数量 · 数据模式</span>
      <span class="drawer-chevron" :class="{ open: agent.settingsOpen }" aria-hidden="true">⌄</span>
    </button>

    <div v-if="agent.settingsOpen" class="drawer-body scroll-thin">
      <div ref="regionSection" class="drawer-section">
        <RegionSelector embedded @focus-map="emit('focus-map')" />
      </div>

      <div class="param-editor">
        <div class="editor-head">参数与数据模式 <span class="muted">修改即回显，来源为 USER_EXPLICIT（优先级最高）</span></div>
        <div class="field-row">
          <label class="field">
            <span class="field-label">推荐新增药店数量 <span class="muted">（0–12）</span></span>
            <input
              ref="countInput"
              v-model.number="countValue"
              type="number"
              min="0"
              max="12"
              step="1"
              class="input input-sm"
              data-testid="precise-count"
              @change="commitCount"
              @keyup.enter="commitCount"
            />
            <span class="mini-hint">0 = 只分析现状（不推荐新增）；1–12 = 推荐数量</span>
          </label>
          <label class="field">
            <span class="field-label">服务半径（米） <span class="muted">（100–5000）</span></span>
            <input
              ref="radiusInput"
              v-model.number="radiusValue"
              type="number"
              min="100"
              max="5000"
              step="50"
              class="input input-sm"
              data-testid="precise-radius"
              @change="commitRadius"
              @keyup.enter="commitRadius"
            />
            <span class="mini-hint">药店服务半径/覆盖阈值（欧氏距离）</span>
          </label>
        </div>
        <label class="field mode-editor">
          <span class="field-label">数据模式</span>
          <select ref="modeSelect" v-model="agent.dataMode" class="select input-sm" data-testid="precise-mode">
            <option value="REAL">REAL · 真实数据</option>
            <option value="MOCK">MOCK · 模拟演示</option>
            <option value="AUTO">AUTO · 优先真实</option>
          </select>
        </label>
        <p class="editor-note">精确设置是高级入口：对话仍是主入口。所有值都会在后端再次校验；非法值不会静默回落到默认值。</p>
        <div v-if="agent.actionError" class="error-box" role="alert">{{ agent.actionError }}</div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.precise-drawer {
  flex: none;
  padding: 0;
  overflow: hidden;
  background: #ffffff;
}
.drawer-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 8px 9px;
  border: none;
  background: #ffffff;
  text-align: left;
  color: #334155;
  min-height: 34px;
}
.drawer-head:hover {
  background: #f8fbff;
}
.drawer-icon {
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 7px;
  background: #f1f5f9;
  color: #475569;
  flex: none;
}
.drawer-title {
  font-size: 12px;
  font-weight: 800;
  color: #1e293b;
  flex: none;
}
.drawer-tag {
  border-radius: 999px;
  border: 1px solid #e2e8f0;
  color: #64748b;
  font-size: 9px;
  padding: 1px 6px;
  flex: none;
}
.drawer-sub {
  font-size: 9.5px;
  color: #94a3b8;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
  min-width: 0;
}
.drawer-chevron {
  font-size: 16px;
  line-height: 1;
  color: #64748b;
  transition: transform 0.15s ease;
  flex: none;
  transform: translateY(-2px);
}
.drawer-chevron.open {
  transform: rotate(180deg) translateY(1px);
}
.drawer-body {
  max-height: min(46vh, 470px);
  overflow-y: auto;
  border-top: 1px solid var(--border);
  padding: 9px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  background: #fbfdff;
}
.drawer-section {
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 9px;
}
.param-editor {
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 9px;
  padding: 9px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.editor-head {
  font-size: 11px;
  font-weight: 700;
  color: #334155;
}
.editor-head .muted {
  font-weight: 400;
  margin-left: 4px;
}
.field-row {
  display: flex;
  gap: 7px;
  align-items: flex-start;
}
.field-row .field {
  flex: 1;
  min-width: 0;
}
.field-row .input {
  width: 100%;
  height: 29px;
  font-size: 12px;
}
.mini-hint {
  display: block;
  font-size: 9px;
  line-height: 1.4;
  color: #94a3b8;
  margin-top: 2px;
}
.mode-editor {
  max-width: 190px;
}
.mode-editor .select {
  width: 100%;
  height: 29px;
  font-size: 11px;
}
.editor-note {
  margin: 0;
  font-size: 9.5px;
  line-height: 1.5;
  color: #94a3b8;
}
</style>
