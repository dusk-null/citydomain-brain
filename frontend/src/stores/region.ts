import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { apiErrorMessage } from '@/api/http'
import { createAddressBuffer, createAdministrative, createDrawing } from '@/api/regions'
import type { CoordinateSystem, GeoJSONGeometry, RegionRecord } from '@/api/types'
import { formatAreaSquareMeters, regionTypeText } from '@/utils/format'

import { useChatStore } from './chat'

export const useRegionStore = defineStore('region', () => {
  const current = ref<RegionRecord | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const chat = useChatStore()

  const hasRegion = computed(() => current.value !== null)

  function describeRegion(region: RegionRecord): string {
    const name = region.name || region.formattedAddress || '当前分析区域'
    const lines = [
      `区域已解析：${name}`,
      `类型：${regionTypeText(region.regionType)} · ${region.geometryType} · 面积约 ${formatAreaSquareMeters(region.areaSquareMeters)}`,
      `来源：${region.sourceProvider}（源坐标 ${region.sourceCoordinateSystem}）→ 内部统一 ${region.coordinateSystem} / ${region.metricCrs}`,
      `几何转换：${region.transformationApplied.join('；')}`,
    ]
    if (region.repairOperations?.length) lines.push(`几何修复：${region.repairOperations.join('；')}`)
    if (region.warnings?.length) lines.push(`提示：${region.warnings.join('；')}`)
    lines.push('接下来请在输入框描述你的分析目标，例如：分析当前药店覆盖情况，并推荐 3 家药店，服务半径 800 米。')
    return lines.join('\n')
  }

  async function run(action: () => Promise<RegionRecord>): Promise<RegionRecord | null> {
    loading.value = true
    error.value = null
    try {
      const region = await action()
      current.value = region
      chat.addAssistant(describeRegion(region), 'info')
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
