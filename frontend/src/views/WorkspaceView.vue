<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ResultPanel from '@/components/analysis/ResultPanel.vue'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import ChatPanel from '@/components/chat/ChatPanel.vue'
import ContextStatusBar from '@/components/chat/ContextStatusBar.vue'
import PreciseSettingsDrawer from '@/components/chat/PreciseSettingsDrawer.vue'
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
const notifiedResults = new Set<string>()
const notifiedErrors = new Set<string>()
const notifiedClarifications = new Set<string>()

const routeTaskId = computed<string | null>(() => {
  const value = route.params.taskId
  return typeof value === 'string' && value.length > 0 ? value : null
})

watch(
  routeTaskId,
  (id) => {
    mapStore.selectCandidate(null)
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

// 精确设置 / 地图绘制产生的手动区域：同步进 Agent 草稿并回执（由 /agent/parse 统一解析+地图定位）
watch(
  () => regionStore.current?.regionId,
  (id) => {
    const region = regionStore.current
    if (!id || !region) return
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

    <div class="workspace-grid">
      <!-- 左栏：Agent 对话主入口（历史消息 / 确认卡 / 澄清卡 / 输入框 / 快捷提示词）+ 可折叠精确设置抽屉 -->
      <aside class="pane left-pane" :class="{ 'mobile-active': mobileTab === 'chat' }" aria-label="Agent 对话与参数">
        <ContextStatusBar />
        <ChatPanel />
        <TaskProgress />
        <ChatComposer />
        <PreciseSettingsDrawer @focus-map="mobileTab = 'map'" />
      </aside>

      <!-- 中栏：地图画布 -->
      <main class="pane center-pane" :class="{ 'mobile-active': mobileTab === 'map' }" aria-label="地图画布">
        <MapCanvas />
      </main>

      <!-- 右栏：分析结果 -->
      <aside class="pane right-pane" :class="{ 'mobile-active': mobileTab === 'analysis' }" aria-label="分析结果">
        <ResultPanel />
      </aside>
    </div>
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
  grid-template-columns: minmax(330px, 360px) minmax(0, 1fr) minmax(360px, 414px);
  overflow: hidden;
}
.pane {
  min-height: 0;
  min-width: 0;
}
.left-pane {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px;
  overflow: hidden;
  background: #f8fafc;
  border-right: 1px solid var(--border);
}
.center-pane {
  display: block;
  position: relative;
  overflow: hidden;
  background: #f4f7fb;
}
.right-pane {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border-left: 1px solid var(--border);
  background: #ffffff;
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
  .mobile-tabs {
    display: flex;
  }
  .workspace-grid {
    display: block;
    position: relative;
  }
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
    grid-template-columns: minmax(320px, 340px) minmax(0, 1fr) minmax(350px, 390px);
  }
}
</style>
