import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { apiErrorMessage } from '@/api/http'
import { createAddressBuffer, createAdministrative, createDrawing } from '@/api/regions'
import type { CoordinateSystem, GeoJSONGeometry, RegionRecord } from '@/api/types'

import { useChatStore } from './chat'

export const useRegionStore = defineStore('region', () => {
  const current = ref<RegionRecord | null>(null)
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
      return region
    } catch (err) {
      error.value = apiErrorMessage(err)
      chat.addError(`区域解析失败：${error.value}`)
      return null
    } finally {
      loading.value = false
    }
  }

  function resolveAdministrative(payload: { name: string; city?: string; level: 'DISTRICT' | 'CITY' | 'PROVINCE' }) {
    return run(() => createAdministrative(payload))
  }

  function resolveAddressBuffer(payload: { address: string; city?: string; radiusMeters: number }) {
    return run(() => createAddressBuffer(payload))
  }

  function resolveDrawing(geometry: GeoJSONGeometry, coordinateSystem: CoordinateSystem) {
    return run(() => createDrawing(geometry, coordinateSystem))
  }

  function setCurrent(region: RegionRecord): void {
    current.value = region
    error.value = null
  }

  function clear(): void {
    current.value = null
    error.value = null
  }

  return { current, loading, error, hasRegion, resolveAdministrative, resolveAddressBuffer, resolveDrawing, setCurrent, clear }
})
