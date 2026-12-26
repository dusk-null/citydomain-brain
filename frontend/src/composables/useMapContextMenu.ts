import { onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
import { useRouter } from 'vue-router'

import { useAgentStore } from '@/stores/agent'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'

export type MapContextAction = 'cancel-drawing' | 'clear-selection'
export interface MapContextMenuState {
  x: number
  y: number
  action: MapContextAction
}

const TERMINAL = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])

function isFinishedTask(taskStore: ReturnType<typeof useTaskStore>): boolean {
  return Boolean(taskStore.result) || TERMINAL.has(String(taskStore.task?.status || ''))
}

/**
 * Shared map-right-click menu, drawing notice and explicit cancellation policy for
 * both map engines. Engine components only render the menu/hint and supply their
 * engine-specific cancel/tooltip callbacks.
 */
export function useMapContextMenu(options: {
  rootRef: Ref<HTMLElement | null>
  cancelDrawing: () => void
  hideTooltip: () => void
}) {
  const agentStore = useAgentStore()
  const mapStore = useMapStore()
  const regionStore = useRegionStore()
  const taskStore = useTaskStore()
  const router = useRouter()
  const menu = ref<MapContextMenuState | null>(null)
  const notice = ref<string | null>(null)
  let noticeTimer: number | null = null

  function showNotice(text: string): void {
    notice.value = text
    if (noticeTimer !== null) window.clearTimeout(noticeTimer)
    noticeTimer = window.setTimeout(() => {
      notice.value = null
      noticeTimer = null
    }, 4000)
  }

  function openMenu(event: MouseEvent, action: MapContextAction): void {
    const rect = options.rootRef.value?.getBoundingClientRect()
    if (!rect) return
    menu.value = {
      action,
      x: Math.max(4, Math.min(event.clientX - rect.left, Math.max(4, rect.width - 92))),
      y: Math.max(4, Math.min(event.clientY - rect.top, Math.max(4, rect.height - 48))),
    }
  }

  function onMapContextMenu(event: MouseEvent): void {
    event.preventDefault()
    if (mapStore.drawMode !== 'browse') {
      openMenu(event, 'cancel-drawing')
      return
    }
    if (agentStore.parsing || agentStore.starting) return
    if (!regionStore.current && !agentStore.draft?.regionResolved && !isFinishedTask(taskStore)) return
    openMenu(event, 'clear-selection')
  }

  function clearSelectionFromContext(): void {
    options.hideTooltip()
    regionStore.clear()
    mapStore.selectCandidate(null)
    agentStore.clearRegionSelection()
    if (isFinishedTask(taskStore)) {
      // Completed result layers/task must also be cleared; otherwise cancelling looks
      // like a no-op because the old result remains rendered over the workspace.
      taskStore.resetAll()
      if (router.currentRoute.value.name === 'task') void router.replace({ name: 'workspace' })
    }
  }

  function onContextMenuAction(): void {
    const action = menu.value?.action
    menu.value = null
    if (action === 'cancel-drawing') options.cancelDrawing()
    else if (action === 'clear-selection') clearSelectionFromContext()
  }

  function dismissMenuOnEscape(event: KeyboardEvent): boolean {
    if (!menu.value) return false
    if (event.key === 'Escape') {
      event.preventDefault()
      menu.value = null
    }
    return true
  }

  function onGlobalPointerDown(event: PointerEvent): void {
    if (menu.value && !(event.target as Element | null)?.closest?.('.map-context-menu')) menu.value = null
  }

  onMounted(() => window.addEventListener('pointerdown', onGlobalPointerDown))
  onBeforeUnmount(() => {
    window.removeEventListener('pointerdown', onGlobalPointerDown)
    if (noticeTimer !== null) window.clearTimeout(noticeTimer)
  })

  return {
    mapContextMenu: menu,
    drawNotice: notice,
    onMapContextMenu,
    onContextMenuAction,
    showDrawNotice: showNotice,
    dismissMenuOnEscape,
  }
}
