import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { apiErrorMessage } from '@/api/http'
import { createDrawing } from '@/api/regions'
import type { CoordinateSystem, GeoJSONGeometry, RegionRecord } from '@/api/types'

import { useChatStore } from './chat'

/** 当前分析区域仅在本标签页会话内恢复，刷新后地图仍应适配该区域；不持久化 token/草稿。 */
const REGION_STORAGE_KEY = 'cdb_region_current_v1'
const MAX_STORED_REGION_LENGTH = 2_000_000

function readStoredRegion(): RegionRecord | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null
    const raw = window.sessionStorage.getItem(REGION_STORAGE_KEY)
    if (!raw || raw.length > MAX_STORED_REGION_LENGTH) return null
    const parsed = JSON.parse(raw) as Partial<RegionRecord>
    const regionId = typeof parsed.regionId === 'string' ? parsed.regionId : ''
    const bbox = parsed.bbox
    if (
      !regionId ||
      !parsed.geometry ||
      typeof parsed.geometry !== 'object' ||
      !Array.isArray(bbox) ||
      bbox.length !== 4 ||
      !bbox.every((value) => typeof value === 'number' && Number.isFinite(value))
    ) {
      return null
    }
    return parsed as RegionRecord
  } catch {
    return null
  }
}

function writeStoredRegion(region: RegionRecord | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    if (!region) {
      window.sessionStorage.removeItem(REGION_STORAGE_KEY)
      return
    }
    const raw = JSON.stringify(region)
    if (raw.length <= MAX_STORED_REGION_LENGTH) window.sessionStorage.setItem(REGION_STORAGE_KEY, raw)
  } catch {
    /* sessionStorage 不可用时仅保留内存态，不阻断分析 */
  }
}

export const useRegionStore = defineStore('region', () => {
  const current = ref<RegionRecord | null>(readStoredRegion())
  const loading = ref(false)
  const error = ref<string | null>(null)
  const chat = useChatStore()

  const hasRegion = computed(() => current.value !== null)

  async function run(action: () => Promise<RegionRecord>): Promise<RegionRecord | null> {
    loading.value = true
    error.value = null
    try {
      const region = await action()
      // 成功消息由 agentStore / /agent/parse 统一回执并带出区域确认卡；这里只写入区域权威结果
      current.value = region
      writeStoredRegion(region)
      return region
    } catch (err) {
      error.value = apiErrorMessage(err)
      chat.addError(`区域解析失败：${error.value}`)
      return null
    } finally {
      loading.value = false
    }
  }

  function resolveDrawing(geometry: GeoJSONGeometry, coordinateSystem: CoordinateSystem) {
    return run(() => createDrawing(geometry, coordinateSystem))
  }

  function setCurrent(region: RegionRecord): void {
    current.value = region
    error.value = null
    writeStoredRegion(region)
  }

  function clear(): void {
    current.value = null
    error.value = null
    writeStoredRegion(null)
  }

  return { current, loading, error, hasRegion, resolveDrawing, setCurrent, clear }
})
