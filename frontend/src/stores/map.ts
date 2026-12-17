import { defineStore } from 'pinia'
import { reactive, ref } from 'vue'

export type DrawMode = 'browse' | 'rectangle' | 'polygon'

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

  function reset(): void {
    selectedCandidateId.value = null
    drawMode.value = 'browse'
    resetVisibility()
  }

  return {
    visible,
    selectedCandidateId,
    drawMode,
    fitRequest,
    isVisible,
    toggleLayer,
    setLayerVisible,
    resetVisibility,
    setDrawMode,
    selectCandidate,
    requestFit,
    reset,
  }
})
