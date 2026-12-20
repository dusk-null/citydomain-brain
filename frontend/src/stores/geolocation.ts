import { defineStore } from 'pinia'
import { ref } from 'vue'

import { requestBrowserLocation } from '@/utils/geolocation'
import type { BrowserLocation } from '@/utils/geolocation'

export type { BrowserLocation } from '@/utils/geolocation'
export { isUserLocationPrompt } from '@/utils/geolocation'

/** 浏览器当前位置（WGS84）共享状态：仅接受浏览器 Geolocation API 的结果。
 * 不读取旧位置缓存、不调用 IP 定位；每次“当前位置/以我为中心”请求都强制重新定位。
 */
export const useGeolocationStore = defineStore('geolocation', () => {
  const position = ref<BrowserLocation | null>(null)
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

  return { position, error, locating, setPosition, clearError, ensurePosition }
})
