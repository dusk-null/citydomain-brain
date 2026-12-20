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

/** 明确地图定位焦点仅在本标签页会话内恢复；不写入 localStorage，不跨会话长期保留。 */
const FOCUS_STORAGE_KEY = 'cdb_map_focus_v1'

function readStoredFocusLocation(): MapFocusLocation | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null
    const raw = window.sessionStorage.getItem(FOCUS_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<MapFocusLocation>
    const longitude = Number(parsed.longitude)
    const latitude = Number(parsed.latitude)
    if (!Number.isFinite(longitude) || !Number.isFinite(latitude) || longitude < -180 || longitude > 180 || latitude < -90 || latitude > 90) return null
    const locationName = String(parsed.locationName || '').trim()
    if (!locationName) return null
    return {
      operation: 'MAP_FLY_TO',
      locationName,
      formattedAddress: parsed.formattedAddress,
      longitude,
      latitude,
      zoom: Number.isFinite(Number(parsed.zoom)) ? Number(parsed.zoom) : 16,
      provider: parsed.provider,
      dataSource: parsed.dataSource,
      coordinateSystem: parsed.coordinateSystem,
      requestId: 0,
    }
  } catch {
    return null
  }
}

function writeStoredFocusLocation(location: MapFocusLocation | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    if (location) window.sessionStorage.setItem(FOCUS_STORAGE_KEY, JSON.stringify(location))
    else window.sessionStorage.removeItem(FOCUS_STORAGE_KEY)
  } catch {
    /* sessionStorage 不可用时只保留内存态，不阻断地图定位 */
  }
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
  walking_blind_spots: true,
  walking_after_coverage: false,
  roads: false,
  waterways: false,
  bridges: false,
}

export const useMapStore = defineStore('map', () => {
  const visible = reactive<Record<string, boolean>>({ ...DEFAULT_VISIBILITY })
  const selectedCandidateId = ref<string | null>(null)
  const drawMode = ref<DrawMode>('browse')
  const fitRequest = ref(0)
  const focusLocation = ref<MapFocusLocation | null>(readStoredFocusLocation())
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

  /** 分析区域适配请求优先级高于旧地图焦点：先取消 focus，再让地图 fit 当前区域。 */
  function requestFit(): void {
    clearFocusLocation()
    fitRequest.value += 1
  }

  /** Agent 的 MAP_FLY_TO 操作：只移动地图/显示标记，不创建区域或分析任务。 */
  function flyToLocation(location: Omit<MapFocusLocation, 'operation' | 'requestId'>): void {
    if (!Number.isFinite(location.longitude) || !Number.isFinite(location.latitude)) return
    focusRequestSequence += 1
    const next: MapFocusLocation = {
      ...location,
      operation: 'MAP_FLY_TO',
      zoom: Number.isFinite(Number(location.zoom)) ? Number(location.zoom) : 16,
      requestId: focusRequestSequence,
    }
    focusLocation.value = next
    writeStoredFocusLocation(next)
  }

  function clearFocusLocation(): void {
    focusLocation.value = null
    writeStoredFocusLocation(null)
  }

  function reset(): void {
    selectedCandidateId.value = null
    drawMode.value = 'browse'
    clearFocusLocation()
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
