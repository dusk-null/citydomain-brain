import { defineStore } from 'pinia'
import { ref } from 'vue'

import { requestBrowserLocation } from '@/utils/geolocation'
import type { BrowserLocation } from '@/utils/geolocation'
import { browserGpsContext, isStaleLocationUpdate, mapLocationContext, normalizeSelectedLocation } from '@/utils/locationContext'
import type { SelectedLocationContext } from '@/utils/locationContext'

export type { BrowserLocation } from '@/utils/geolocation'
export { isUserLocationPrompt } from '@/utils/geolocation'

const SELECTED_LOCATION_KEY = 'cdb_selected_location_v1'

function readStoredSelectedLocation(): SelectedLocationContext | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null
    const raw = window.sessionStorage.getItem(SELECTED_LOCATION_KEY)
    if (!raw) return null
    return normalizeSelectedLocation(JSON.parse(raw))
  } catch {
    return null
  }
}

function persistSelectedLocation(context: SelectedLocationContext | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return
    if (context) window.sessionStorage.setItem(SELECTED_LOCATION_KEY, JSON.stringify(context))
    else window.sessionStorage.removeItem(SELECTED_LOCATION_KEY)
  } catch {
    /* sessionStorage 不可用时仅保留内存状态 */
  }
}

/** 位置状态：
 * - position：浏览器 Geolocation API 获取的真实设备位置（仅 BROWSER_GPS 来源，不含 IP/POI）；
 * - selectedLocation：空间分析默认使用的统一位置上下文（MAP_POI / ADDRESS / BROWSER_GPS）。
 * 两者分开保存；选择 POI 不会把坐标伪装成浏览器 GPS。
 */
export const useGeolocationStore = defineStore('geolocation', () => {
  const position = ref<BrowserLocation | null>(null)
  const selectedLocation = ref<SelectedLocationContext | null>(readStoredSelectedLocation())
  const error = ref<string | null>(null)
  const locating = ref(false)
  let pending: Promise<BrowserLocation | null> | null = null

  function setPosition(location: BrowserLocation): void {
    position.value = location
    error.value = null
  }

  function clearError(): void {
    error.value = null
  }

  /** 只有更新的 requestId 才能覆盖当前选定位置；旧异步响应会被拒绝。 */
  function setSelectedLocation(context: SelectedLocationContext): boolean {
    const normalized = normalizeSelectedLocation(context)
    if (!normalized) return false
    const currentRequestId = selectedLocation.value?.requestId ?? null
    if (isStaleLocationUpdate(currentRequestId, normalized.requestId)) {
      return false
    }
    selectedLocation.value = normalized
    persistSelectedLocation(normalized)
    return true
  }

  function updateSelectedFromMapData(data: Record<string, any>, requestId: number | null = null): SelectedLocationContext | null {
    const context = mapLocationContext(data, requestId)
    if (!context) return null
    return setSelectedLocation(context) ? context : null
  }

  function selectBrowserGps(
    location: BrowserLocation,
    options: { requestId?: number | null; onlyIfNoSelection?: boolean } = {},
  ): SelectedLocationContext | null {
    if (options.onlyIfNoSelection && selectedLocation.value) return null
    const context = browserGpsContext(location, options.requestId ?? Date.now())
    if (!context) return null
    return setSelectedLocation(context) ? context : null
  }

  function clearSelectedLocation(): void {
    selectedLocation.value = null
    persistSelectedLocation(null)
  }

  async function ensurePosition(timeoutMs = 10_000): Promise<BrowserLocation | null> {
    // Do not return a previously stored position: explicit "my location" requests are fresh.
    // Also clear it first so a failed fresh request can never fall back to stale coordinates.
    position.value = null
    if (pending) return pending
    locating.value = true
    error.value = null
    pending = (async () => {
      try {
        const result = await requestBrowserLocation(
          typeof navigator !== 'undefined' ? navigator.geolocation : null,
          { timeoutMs },
        )
        if (!result.ok) {
          error.value = result.message
          return null
        }
        setPosition(result.location)
        return result.location
      } finally {
        locating.value = false
        pending = null
      }
    })()
    return pending
  }

  return {
    position,
    selectedLocation,
    error,
    locating,
    setPosition,
    clearError,
    ensurePosition,
    setSelectedLocation,
    updateSelectedFromMapData,
    selectBrowserGps,
    clearSelectedLocation,
  }
})
