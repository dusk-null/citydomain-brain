<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ResultPanel from '@/components/analysis/ResultPanel.vue'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import ChatPanel from '@/components/chat/ChatPanel.vue'
import TaskProgress from '@/components/chat/TaskProgress.vue'
import MapCanvas from '@/components/map/MapCanvas.vue'
import { useAgentStore } from '@/stores/agent'
import { useChatStore } from '@/stores/chat'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'

type MobileTab = 'chat' | 'map' | 'analysis'

const route = useRoute()
const router = useRouter()
const chat = useChatStore()
const agentStore = useAgentStore()
const mapStore = useMapStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()

const mobileTab = ref<MobileTab>('chat')
const leftCollapsed = ref(false)
const rightCollapsed = ref(false)
const currentRegionLabel = computed(() => {
  const region = regionStore.current
  return region?.name || region?.formattedAddress || (region ? `${region.geometryType} 区域` : '未选择分析区域')
})
const workspaceMode = computed(() => {
  if (taskStore.task?.effectiveDataMode) return taskStore.task.effectiveDataMode
  if (taskStore.result?.dataMode.effectiveDataMode) return taskStore.result.dataMode.effectiveDataMode
  return agentStore.dataMode
})
const taskStatus = computed(() => taskStore.task?.status ?? 'IDLE')
const notifiedResults = new Set<string>()
const notifiedErrors = new Set<string>()
const notifiedClarifications = new Set<string>()

const routeTaskId = computed<string | null>(() => {
  const value = route.params.taskId
  return typeof value === 'string' && value.length > 0 ? value : null
})

watch(
  routeTaskId,
  (id, oldId) => {
    mapStore.selectCandidate(null)
    // 刷新 /workspace 时保留本标签页上次明确地图定位的焦点；真正切换路由或进入任务页时才清除。
    if (oldId !== undefined || id !== null) mapStore.clearFocusLocation()
    if (id) {
      void taskStore.attach(id)
    } else {
      taskStore.resetAll()
    }
  },
  { immediate: true },
)

// 分析完成后，把摘要作为助手消息写入对话
watch(
  () => taskStore.result?.taskId,
  () => {
    const result = taskStore.result
    if (!result || notifiedResults.has(result.taskId)) return
    notifiedResults.add(result.taskId)
    chat.addAssistant(
      `分析完成（生效数据模式：${result.dataMode.effectiveDataMode}）。\n${result.summary}\n\n已在地图上提供独立 GeoJSON 图层；右侧面板展示指标口径、候选点证据、What-if 方案与数据质量/限制。`,
      'result',
    )
    if (window.innerWidth <= 1100) mobileTab.value = 'analysis'
  },
)

// 澄清暂停提示
watch(
  () => taskStore.task?.clarification?.fields?.map((f) => f.parameterName).join(','),
  (fieldKey) => {
    const taskId = taskStore.task?.taskId
    if (!taskId || !fieldKey || taskStore.task?.status !== 'WAITING_CLARIFICATION') return
    const key = `${taskId}|${fieldKey}`
    if (notifiedClarifications.has(key)) return
    notifiedClarifications.add(key)
    chat.addAssistant(
      '这个问题还缺少关键参数，系统不会编造安全默认值。我已暂停在同一任务上，请在下方澄清表单中补充答案后继续；补充后任务状态会回到队列并继续执行。',
      'info',
    )
  },
  { immediate: true },
)

// 失败提示
watch(
  () => taskStore.task?.error?.code,
  () => {
    const task = taskStore.task
    if (!task || !task.error) return
    const key = `${task.taskId}|${task.error.code}|${task.error.stage ?? ''}`
    if (notifiedErrors.has(key)) return
    notifiedErrors.add(key)
    chat.addAssistant(`任务失败（${task.error.code}）：${task.error.message}${task.error.stage ? `\n失败阶段：${task.error.stage}` : ''}`, 'error')
  },
)

// 选择了新区域：若当前展示的是旧区域的已完成结果，则退出旧任务视图，避免图层与区域错配
watch(
  () => regionStore.current?.regionId,
  (id, oldId) => {
    if (id && oldId && id !== oldId && taskStore.result && !taskStore.isActive) {
      if (taskStore.result.region?.regionId && taskStore.result.region.regionId !== id) {
        taskStore.resetAll()
        mapStore.selectCandidate(null)
        if (route.name === 'task') void router.replace({ name: 'workspace' })
      }
    }
  },
)

// 地图绘制产生的区域：同步进 Agent 草稿并回执（由 /agent/parse 统一解析+地图定位）
watch(
  () => regionStore.current?.regionId,
  (id) => {
    const region = regionStore.current
    if (!id || !region) return
    // 新的分析区域优先于旧地图焦点；区域 fit 后该焦点不得继续占用地图。
    mapStore.clearFocusLocation()
    if (agentStore.draft?.regionId === region.regionId) return
    void agentStore.syncCurrentRegion(region)
  },
)

onBeforeUnmount(() => {
  taskStore.stopStream()
})
</script>

<template>
  <div class="workspace-wrap">
    <header class="station-bar">
      <div class="station-heading">
        <span class="station-kicker">WORKSPACE</span>
        <strong>空间分析站</strong>
        <span class="station-sep"></span>
        <span class="station-region" :title="currentRegionLabel">{{ currentRegionLabel }}</span>
      </div>
      <div class="station-status">
        <span class="station-mode" :class="{ mock: workspaceMode === 'MOCK' }">{{ workspaceMode }}</span>
        <span class="station-task" :class="`task-${taskStatus.toLowerCase()}`">{{ taskStatus === 'IDLE' ? '待命' : taskStatus }}</span>
        <button class="station-toggle" type="button" :aria-pressed="!leftCollapsed" @click="leftCollapsed = !leftCollapsed">
          <span class="toggle-rule"></span> 助手
        </button>
        <button class="station-toggle" type="button" :aria-pressed="!rightCollapsed" @click="rightCollapsed = !rightCollapsed">
          结果 <span class="toggle-rule"></span>
        </button>
      </div>
    </header>
    <div class="mobile-tabs" role="tablist" aria-label="工作台面板切换">
      <button type="button" role="tab" :aria-selected="mobileTab === 'chat'" :class="{ active: mobileTab === 'chat' }" @click="mobileTab = 'chat'">
        对话与参数
        <span v-if="taskStore.isActive" class="tab-dot"></span>
      </button>
      <button type="button" role="tab" :aria-selected="mobileTab === 'map'" :class="{ active: mobileTab === 'map' }" @click="mobileTab = 'map'">地图与图层</button>
      <button type="button" role="tab" :aria-selected="mobileTab === 'analysis'" :class="{ active: mobileTab === 'analysis' }" @click="mobileTab = 'analysis'">
        分析结果
        <span v-if="taskStore.result" class="tab-dot green"></span>
      </button>
    </div>

    <div class="workspace-grid" :class="{ 'left-collapsed': leftCollapsed, 'right-collapsed': rightCollapsed }">
      <!-- 左栏：Agent 对话主入口（历史消息 / 确认卡 / 澄清卡 / 输入框 / 快捷提示词） -->
      <aside v-show="!leftCollapsed" class="pane left-pane" :class="{ 'mobile-active': mobileTab === 'chat' }" aria-label="Agent 对话与参数">
        <div class="pane-label"><span>01</span> AI 空间顾问 <small>理解需求 · 组织分析</small></div>
        <ChatPanel />
        <TaskProgress />
        <ChatComposer />
      </aside>

      <!-- 中栏：地图画布 -->
      <main class="pane center-pane" :class="{ 'mobile-active': mobileTab === 'map' }" aria-label="地图画布">
        <MapCanvas />
      </main>

      <!-- 右栏：分析结果 -->
      <aside v-show="!rightCollapsed" class="pane right-pane" :class="{ 'mobile-active': mobileTab === 'analysis' }" aria-label="分析结果">
        <div class="pane-label"><span>03</span> 分析结果 <small>指标 · 方案 · 数据口径</small></div>
        <ResultPanel />
      </aside>
    </div>
    <footer class="station-foot">
      <span>WGS84 / EPSG:4326 输出 · 计算投影由任务区域决定</span>
      <span class="foot-sep">·</span>
      <span>欧氏缓冲区覆盖 ≠ 真实步行可达性</span>
      <span class="foot-right">需求为代理模型 · 候选点不等于可建设地块</span>
    </footer>
  </div>
</template>

<style scoped>
.workspace-wrap {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.workspace-grid {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(300px, 338px) minmax(0, 1fr) minmax(328px, 390px);
  overflow: hidden;
  transition: grid-template-columns 0.16s ease;
}
.workspace-grid.left-collapsed { grid-template-columns: 0px minmax(0, 1fr) minmax(328px, 390px); }
.workspace-grid.right-collapsed { grid-template-columns: minmax(300px, 338px) minmax(0, 1fr) 0px; }
.workspace-grid.left-collapsed.right-collapsed { grid-template-columns: 0px minmax(0, 1fr) 0px; }
.station-bar {
  flex: 0 0 34px; height: 34px; display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 0 14px; background: var(--panel); border-bottom: 1px solid var(--border); color: var(--text-2);
}
.station-heading { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 11px; }
.station-kicker { font-family: var(--font-mono); font-size: 9px; letter-spacing: 0.12em; color: var(--muted); }
.station-heading strong { font-weight: 650; font-size: 11.5px; letter-spacing: 0.03em; white-space: nowrap; }
.station-sep { width: 1px; height: 12px; background: var(--border-strong); }
.station-region { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--muted); }
.station-status { display: flex; align-items: center; gap: 8px; flex: none; }
.station-mode, .station-task { font-family: var(--font-mono); font-size: 9px; letter-spacing: 0.05em; border: 1px solid var(--border); padding: 2px 6px; border-radius: 2px; color: var(--muted); }
.station-mode.mock { color: var(--orange); border-color: #ceb49e; background: var(--orange-soft); }
.station-task.task-running, .station-task.task-queued { color: var(--primary); border-color: #abc3bd; }
.station-task.task-completed { color: var(--accent); border-color: #abc3bd; }
.station-task.task-failed { color: var(--danger); border-color: #d9b2aa; }
.station-toggle { display: inline-flex; align-items: center; gap: 4px; border: 0; border-left: 1px solid var(--border); background: transparent; color: var(--text-2); font-size: 10px; height: 18px; padding: 0 0 0 9px; }
.station-toggle[aria-pressed='false'] { color: var(--muted); }
.station-toggle:hover { color: var(--primary); }
.toggle-rule { width: 7px; height: 7px; border: 1px solid currentColor; display: inline-block; }
.pane-label { flex: none; display: flex; align-items: baseline; gap: 6px; font-size: 10px; font-weight: 650; letter-spacing: 0.06em; color: var(--text-2); border-bottom: 1px solid var(--border); padding: 7px 2px 6px; }
.pane-label span { font-family: var(--font-mono); font-size: 8.5px; color: var(--primary); letter-spacing: 0.08em; }
.pane-label small { font-weight: 400; font-size: 9px; color: var(--muted); letter-spacing: 0.02em; margin-left: auto; }
.station-foot { flex: 0 0 22px; height: 22px; display: flex; align-items: center; gap: 8px; padding: 0 14px; border-top: 1px solid var(--border); background: var(--panel-soft); color: var(--muted); font-size: 9px; font-family: var(--font-mono); white-space: nowrap; overflow: hidden; }
.foot-sep { color: var(--border-strong); }
.foot-right { margin-left: auto; }
.pane {
  min-height: 0;
  min-width: 0;
}
.left-pane {
  display: flex;
  flex-direction: column;
  gap: 0;
  padding: 0 11px 8px;
  overflow: hidden;
  background: var(--panel);
  border-right: 1px solid var(--border);
}
.center-pane {
  display: block;
  position: relative;
  overflow: hidden;
  background: #e8e6df;
}
.right-pane {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--border);
  background: var(--panel);
  padding: 0 2px;
}
.mobile-tabs {
  display: none;
  flex: none;
  background: #ffffff;
  border-bottom: 1px solid var(--border);
  padding: 0 8px;
  gap: 2px;
}
.mobile-tabs button {
  position: relative;
  flex: 1;
  border: none;
  background: transparent;
  height: 40px;
  font-size: 12.5px;
  font-weight: 600;
  color: #64748b;
  border-bottom: 2px solid transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
}
.mobile-tabs button.active {
  color: var(--primary-600);
  border-bottom-color: var(--primary);
}
.tab-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #f59e0b;
}
.tab-dot.green {
  background: #22c55e;
}

@media (max-width: 1100px) {
  .station-bar { flex-basis: 34px; }
  .station-status .station-toggle { display: none; }
  .station-kicker, .station-sep, .station-region { display: none; }
  .station-foot { display: none; }
  .mobile-tabs {
    display: flex;
  }
  .workspace-grid {
    display: block;
    position: relative;
  }
  .workspace-grid.left-collapsed, .workspace-grid.right-collapsed, .workspace-grid.left-collapsed.right-collapsed { display: block; }
  .pane-label { display: none; }
  .pane {
    height: 100%;
  }
  .pane:not(.mobile-active) {
    display: none;
  }
  .left-pane.mobile-active {
    display: flex;
    border-right: none;
  }
  .right-pane.mobile-active {
    display: flex;
    border-left: none;
  }
}
@media (max-width: 1280px) and (min-width: 1101px) {
  .workspace-grid {
    grid-template-columns: minmax(290px, 315px) minmax(0, 1fr) minmax(318px, 360px);
  }
}
</style>
