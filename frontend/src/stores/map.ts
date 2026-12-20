import { defineStore } from 'pinia'
import { reactive, ref } from 'vue'

export type DrawMode = 'browse' | 'rectangle' | 'polygon'

export interface MapFocusLocation {
  operation: 'MAP_FLY_TO'
  locationName: string
  formattedAddress?: string
  longitude: number
  latitude: number
  zoom: number
  provider?: string
  dataSource?: string
  coordinateSystem?: string
  requestId: number
}

/** 图层默认可见性：核心结论图层默认显示，底图细节与代理网格按需加载。 */
const DEFAULT_VISIBILITY: Record<string, boolean> = {
  region: true,
  coverage: true,
  uncovered_areas: true,
  facilities: true,
  candidates: true,
  candidate_service_areas: false,
  demand_proxy: false,
  roads: false,
  waterways: false,
  bridges: false,
}

export const useMapStore = defineStore('map', () => {
  const visible = reactive<Record<string, boolean>>({ ...DEFAULT_VISIBILITY })
  const selectedCandidateId = ref<string | null>(null)
  const drawMode = ref<DrawMode>('browse')
  const fitRequest = ref(0)
  const focusLocation = ref<MapFocusLocation | null>(null)
  let focusRequestSequence = 0

  function isVisible(layerId: string): boolean {
    return visible[layerId] !== false
  }

  function toggleLayer(layerId: string): void {
    visible[layerId] = !isVisible(layerId)
  }

  function setLayerVisible(layerId: string, value: boolean): void {
    visible[layerId] = value
  }

  function resetVisibility(): void {
    for (const key of Object.keys(visible)) delete visible[key]
    Object.assign(visible, DEFAULT_VISIBILITY)
  }

  function setDrawMode(mode: DrawMode): void {
    drawMode.value = mode
  }

  function selectCandidate(candidateId: string | null): void {
    selectedCandidateId.value = candidateId
  }

  function requestFit(): void {
    fitRequest.value += 1
  }

  /** Agent 的 MAP_FLY_TO 操作：只移动地图/显示标记，不创建区域或分析任务。 */
  function flyToLocation(location: Omit<MapFocusLocation, 'operation' | 'requestId'>): void {
    if (!Number.isFinite(location.longitude) || !Number.isFinite(location.latitude)) return
    focusRequestSequence += 1
    focusLocation.value = {
      ...location,
      operation: 'MAP_FLY_TO',
      zoom: Number.isFinite(Number(location.zoom)) ? Number(location.zoom) : 16,
      requestId: focusRequestSequence,
    }
  }

  function clearFocusLocation(): void {
    focusLocation.value = null
  }

  function reset(): void {
    selectedCandidateId.value = null
    drawMode.value = 'browse'
    focusLocation.value = null
    resetVisibility()
  }

  return {
    visible,
    selectedCandidateId,
    drawMode,
    fitRequest,
    focusLocation,
    isVisible,
    toggleLayer,
    setLayerVisible,
    resetVisibility,
    setDrawMode,
    selectCandidate,
    requestFit,
    flyToLocation,
    clearFocusLocation,
    reset,
  }
})
