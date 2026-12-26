import { computed, watch } from 'vue'

import type { LayerPayload } from '@/api/types'
import { SLOPE_BUCKETS } from '@/utils/slope'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'

/** 图层绘制顺序（两套地图引擎渲染一致的叠放关系）。 */
export const MAP_LAYER_ORDER = [
  'region',
  'coverage',
  'uncovered_areas',
  'roads',
  'walking_slopes',
  'waterways',
  'bridges',
  'candidate_service_areas',
  'facilities',
  'candidates',
] as const

const LEGEND_CATALOG: Array<{ layerId: string; label: string; shape: string; color: string }> = [
  { layerId: 'region', label: '分析区域边界', shape: 'polygon', color: '#0f172a' },
  { layerId: 'coverage', label: '现有服务覆盖区（欧氏）', shape: 'polygon', color: '#2563eb' },
  { layerId: 'uncovered_areas', label: '服务薄弱 / 未覆盖区', shape: 'polygon', color: '#ea580c' },
  { layerId: 'facilities', label: '现有药店 POI', shape: 'dot', color: '#dc2626' },
  { layerId: 'candidate_service_areas', label: '推荐候选点服务范围', shape: 'polygon', color: '#10b981' },
  { layerId: 'roads', label: '道路', shape: 'line', color: '#94a3b8' },
  { layerId: 'waterways', label: '水系', shape: 'line', color: '#38bdf8' },
  { layerId: 'bridges', label: '桥梁 / 隧道', shape: 'line', color: '#7c3aed' },
]

export interface LegendItem {
  label: string
  shape: string
  color: string
}

/**
 * 两套地图画布（矢量兜底 / 高德 JS API）共用的图层选择、按需加载、图例与范围计算。
 * 避免同一份图层顺序/图例/可见性逻辑在两处各自演化（此前高德侧已漏掉步行图层图例）。
 */
export function useMapLayers() {
  const mapStore = useMapStore()
  const regionStore = useRegionStore()
  const taskStore = useTaskStore()

  // 区域已绘制但后端尚未返回 region 图层时，用本地区域几何构造合成图层，保证地图立即可见
  const syntheticRegionLayer = computed<LayerPayload | null>(() => {
    const region = regionStore.current
    if (!region) return null
    if (taskStore.layerPayloads.region) return null
    return {
      layerId: 'region',
      layerType: 'region',
      title: '当前分析区域',
      source: region.sourceProvider,
      featureCount: 1,
      coordinateSystem: 'WGS84',
      coordinateSemantic: 'GeoJSON [longitude, latitude]，WGS84（EPSG:4326）',
      qualityStatus: region.repairOperations.length ? 'DEGRADED' : 'GOOD',
      warnings: region.warnings,
      dataMode: taskStore.effectiveMode ?? 'REAL',
      updatedAt: region.createdAt,
      url: '',
      geojson: {
        type: 'FeatureCollection',
        features: [
          {
            type: 'Feature',
            geometry: region.geometry,
            properties: {
              name: region.name || region.formattedAddress || '当前分析区域',
              areaSquareMeters: region.areaSquareMeters,
              regionId: region.regionId,
            },
          },
        ],
      },
    }
  })

  const visibleLayers = computed<LayerPayload[]>(() => {
    const map = new Map<string, LayerPayload>()
    const synthetic = syntheticRegionLayer.value
    if (synthetic) map.set('region', synthetic)
    for (const [id, payload] of Object.entries(taskStore.layerPayloads)) map.set(id, payload)
    const orderedIds = [
      ...MAP_LAYER_ORDER.filter((id) => map.has(id)),
      ...Object.keys(taskStore.layerPayloads).filter((id) => !(MAP_LAYER_ORDER as readonly string[]).includes(id)),
    ]
    return orderedIds
      .map((id) => map.get(id))
      .filter((layer): layer is LayerPayload => Boolean(layer))
      .filter((layer) => mapStore.isVisible(layer.layerId) && (layer.geojson?.features?.length ?? 0) > 0)
  })

  const visibleLayerIds = computed(() => new Set(visibleLayers.value.map((layer) => layer.layerId)))

  const legendItems = computed<LegendItem[]>(() => {
    const items: LegendItem[] = LEGEND_CATALOG.filter((item) => visibleLayerIds.value.has(item.layerId)).map((item) => ({
      label: item.label,
      shape: item.shape,
      color: item.color,
    }))
    if (visibleLayerIds.value.has('walking_slopes')) {
      for (const bucket of SLOPE_BUCKETS) items.push({ label: `坡度 ${bucket.label}`, shape: 'line', color: bucket.color })
    }
    if (visibleLayerIds.value.has('candidates')) {
      items.push({ label: 'MCLP 选中候选（数字为标记序号）', shape: 'ring', color: '#059669' })
      items.push({ label: '未入选候选（右侧列表查看/点击高亮）', shape: 'dot', color: '#f59e0b' })
    }
    return items
  })

  function syncVisibleLayerLoads(): void {
    for (const meta of taskStore.layersMeta) {
      if (mapStore.isVisible(meta.layerId)) void taskStore.ensureLayer(meta.layerId)
    }
  }

  watch(
    () => `${taskStore.taskId ?? ''}:${taskStore.layersMeta.map((m) => m.layerId).join(',')}`,
    () => syncVisibleLayerLoads(),
    { immediate: true },
  )
  watch(
    () => Object.keys(mapStore.visible).map((key) => `${key}:${mapStore.visible[key]}`).join(','),
    () => syncVisibleLayerLoads(),
  )

  /** 优先使用结果区域 bbox，其次当前绘制区域 bbox。 */
  function preferredBbox(): [number, number, number, number] | null {
    const resultBbox = taskStore.result?.region?.bbox
    if (resultBbox && resultBbox.length === 4) return resultBbox
    const current = regionStore.current?.bbox
    if (current && current.length === 4) return current
    return null
  }

  return { visibleLayers, visibleLayerIds, legendItems, preferredBbox, syncVisibleLayerLoads }
}
