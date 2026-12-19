import { defineStore } from 'pinia'
import { ref } from 'vue'

export interface BrowserLocation {
  longitude: number
  latitude: number
  accuracy: number
}

/** 浏览器当前位置（WGS84）共享状态：地图定位成功后写入，Agent 请求在“当前位置”意图时上送。 */
export const useGeolocationStore = defineStore('geolocation', () => {
  const position = ref<BrowserLocation | null>(null)

  function setPosition(location: BrowserLocation): void {
    position.value = {
      longitude: Number(location.longitude),
      latitude: Number(location.latitude),
      accuracy: Number.isFinite(Number(location.accuracy)) ? Math.max(0, Number(location.accuracy)) : 0,
    }
  }

  /** 若尚无位置则向浏览器请求一次（仅当用户提到“当前位置/我的位置”等时调用）。 */
  async function ensurePosition(timeoutMs = 8000): Promise<BrowserLocation | null> {
    if (position.value) return position.value
    if (typeof navigator === 'undefined' || !navigator.geolocation) return null
    return await new Promise((resolve) => {
      navigator.geolocation.getCurrentPosition(
        (result) => {
          const location: BrowserLocation = {
            longitude: result.coords.longitude,
            latitude: result.coords.latitude,
            accuracy: Number(result.coords.accuracy) || 0,
          }
          setPosition(location)
          resolve(location)
        },
        () => resolve(null),
        { enableHighAccuracy: true, timeout: timeoutMs, maximumAge: 0 },
      )
    })
  }

  return { position, setPosition, ensurePosition }
})
