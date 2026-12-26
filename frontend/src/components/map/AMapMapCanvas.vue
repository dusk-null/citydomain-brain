<script setup lang="ts">
/**
 * 高德地图 JS API 2.0 地图引擎。
 *
 * 坐标职责：
 * - 内部区域 / 图层 / 候选点 / 需求网格统一 WGS84；显示到高德底图前逐点做 WGS84 → GCJ-02 专用偏移转换；
 * - 高德地图 / MouseTool 返回的坐标是 GCJ-02；用户绘制区域原样以 coordinateSystem:"GCJ02" 提交后端，
 *   由后端使用独立偏移算法纠偏到内部 WGS84（不做 to_crs 代替，也不在前端误标为 WGS84）；
 * - 光标读数的 GCJ-02 坐标在界面转回 WGS84 展示，与结果口径一致。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import type { LayerPayload } from '@/api/types'
import { useAgentStore } from '@/stores/agent'
import { useGeolocationStore } from '@/stores/geolocation'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'
import { gcj02ToWgs84, wgs84ToGcj02 } from '@/utils/amapCoords'
import { errorMessage, loadAmapJsApi } from '@/utils/amapLoader'
import { DEFAULT_MAP_LOCATION } from '@/utils/mapDefaults'
import { polygonHasArea } from '@/utils/mapDrawing'
import { slopeColor, slopeTooltip } from '@/utils/slope'

import { useMapLayers } from '@/composables/useMapLayers'

import LayerControl from './LayerControl.vue'

const props = defineProps<{ amapKey: string; securityCode: string }>()
const emit = defineEmits<{ (e: 'fallback', reason: string): void }>()

const mapStore = useMapStore()
const router = useRouter()
const geolocationStore = useGeolocationStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()
const agentStore = useAgentStore()
const { visibleLayers, legendItems, preferredBbox } = useMapLayers()

const rootRef = ref<HTMLDivElement | null>(null)
const containerRef = ref<HTMLDivElement | null>(null)
const ready = ref(false)
const userLocated = ref(false)
const initialLocationPending = ref(false)
const defaultViewShown = ref(false)
const mapContextMenu = ref<{ x: number; y: number; action: 'cancel-drawing' | 'clear-selection' } | null>(null)
const drawNotice = ref<string | null>(null)
let drawNoticeTimer: number | null = null
const userAccuracy = ref(0)
const mouseToolReady = ref(false)
const renderedLayerIds = ref<string[]>([])
const zoomLevel = ref<number>(12)
const cursorLngLat = ref<[number, number] | null>(null)
const hoverTooltip = ref<{ x: number; y: number; title: string; lines: string[] } | null>(null)

let unmounted = false
let amapApi: any = null
let mapInstance: any = null
let mouseTool: any = null
let userLocationMarker: any = null
let userAccuracyCircle: any = null
let focusLocationMarker: any = null
let bestUserAccuracy = Number.POSITIVE_INFINITY
let resizeObserver: ResizeObserver | null = null

const overlayGroups = new Map<string, any[]>()
const builtRefs = new Map<string, { payload: LayerPayload; selectedId: string | null }>()

// --------------------------------------------------------------- map engine
const Z_INDEX: Record<string, number> = {
  region: 10,
  coverage: 20,
  uncovered_areas: 30,
  waterways: 35,
  roads: 40,
  bridges: 50,
  walking_slopes: 46,
  candidate_service_areas: 60,
  facilities: 80,
  candidates: 90,
}

const POLYGON_STYLE: Record<string, Record<string, any>> = {
  region: { strokeColor: '#0f172a', strokeWeight: 2, fillColor: '#0f172a', fillOpacity: 0.02, clickable: false },
  coverage: { strokeColor: '#2563eb', strokeWeight: 1, strokeOpacity: 0.55, fillColor: '#2563eb', fillOpacity: 0.23, clickable: false },
  uncovered_areas: { strokeColor: '#ea580c', strokeWeight: 1.3, strokeStyle: 'dashed', fillColor: '#f97316', fillOpacity: 0.25, clickable: false },
  candidate_service_areas: { strokeColor: '#059669', strokeWeight: 1.2, strokeStyle: 'dashed', fillColor: '#10b981', fillOpacity: 0.08, clickable: false },
  waterways: { strokeColor: '#38bdf8', strokeWeight: 1, fillColor: '#7dd3fc', fillOpacity: 0.5, clickable: false },
}
const LINE_STYLE: Record<string, Record<string, any>> = {
  roads: { strokeColor: '#94a3b8', strokeWeight: 1.1, strokeOpacity: 0.85 },
  waterways: { strokeColor: '#38bdf8', strokeWeight: 1.6, strokeOpacity: 0.9 },
  bridges: { strokeColor: '#7c3aed', strokeWeight: 2.2, strokeOpacity: 0.9 },
  walking_slopes: { strokeColor: '#eab308', strokeWeight: 2.4, strokeOpacity: 0.95 },
}

function gcjPath(ring: any[]): [number, number][] {
  return ring.map((point) => wgs84ToGcj02(Number(point[0]), Number(point[1])))
}

function buildLayerOverlays(layer: LayerPayload, selectedCandidateId: string | null): any[] {
  const overlays: any[] = []
  const layerId = layer.layerId
  const zIndex = Z_INDEX[layerId] ?? 50
  for (const feature of layer.geojson?.features ?? []) {
    const geometry = feature.geometry
    if (!geometry) continue
    const featureProps = feature.properties ?? {}
    if (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon') {
      const polygons: any[] = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates
      for (const rings of polygons) {
        if (!Array.isArray(rings)) continue
        const path = rings.map((ring: any[]) => gcjPath(ring))
        const style = POLYGON_STYLE[layerId] ?? POLYGON_STYLE.coverage
        overlays.push(new amapApi.Polygon({ path, zIndex, ...style }))
      }
    } else if (geometry.type === 'LineString' || geometry.type === 'MultiLineString') {
      const lines: any[] = geometry.type === 'LineString' ? [geometry.coordinates] : geometry.coordinates
      const baseStyle = LINE_STYLE[layerId] ?? LINE_STYLE.roads
      const style =
        layerId === 'walking_slopes'
          ? { ...baseStyle, strokeColor: slopeColor(String(featureProps.slopeBucket || 'FLAT')) }
          : baseStyle
      for (const coordinates of lines) {
        if (!Array.isArray(coordinates)) continue
        const polyline = new amapApi.Polyline({
          path: gcjPath(coordinates),
          zIndex,
          clickable: layerId === 'walking_slopes',
          showDir: false,
          ...style,
        })
        if (layerId === 'walking_slopes') {
          polyline.on('mouseover', (event: any) => showPolylineTooltip(event, featureProps))
          polyline.on('mouseout', hideTooltip)
        }
        overlays.push(polyline)
      }
    } else if (geometry.type === 'Point') {
      const coords = geometry.coordinates
      if (!Array.isArray(coords) || coords.length < 2) continue
      const [gLng, gLat] = wgs84ToGcj02(Number(coords[0]), Number(coords[1]))
      if (layerId === 'facilities') {
        const marker = new amapApi.Marker({
          position: [gLng, gLat],
          anchor: 'center',
          content: '<div class="cdb-amap-facility"></div>',
          zIndex,
          extData: featureProps,
        })
        marker.on('mouseover', () => showMarkerTooltip(marker, 'facilities', featureProps))
        marker.on('mouseout', hideTooltip)
        overlays.push(marker)
      } else if (layerId === 'candidates') {
        const picked = Boolean(featureProps.selectedByOptimization)
        const active = featureProps.candidateId === selectedCandidateId
        // 默认只标出 MCLP 推荐选中点；其余候选在右侧列表查看，点击某行时再临时高亮该点，避免地图被几十个候选点淹没
        if (!picked && !active) continue
        const classes = ['cdb-amap-candidate', picked ? 'picked' : '', active ? 'active' : ''].filter(Boolean).join(' ')
        const content = picked
          ? `<div class="${classes}"><span>${featureProps.optimizationRank ?? ''}</span></div>`
          : `<div class="${classes}"></div>`
        const marker = new amapApi.Marker({
          position: [gLng, gLat],
          anchor: 'center',
          content,
          zIndex: active ? 96 : picked ? 92 : 91,
          extData: featureProps,
        })
        marker.on('mouseover', () => showMarkerTooltip(marker, 'candidates', featureProps))
        marker.on('mouseout', hideTooltip)
        marker.on('click', () => {
          mapStore.selectCandidate(String(featureProps.candidateId))
          mapStore.setLayerVisible('candidates', true)
        })
        overlays.push(marker)
      } else {
        overlays.push(
          new amapApi.CircleMarker({
            center: [gLng, gLat],
            radius: 3,
            fillColor: '#64748b',
            fillOpacity: 1,
            strokeWeight: 0,
            zIndex,
            clickable: false,
          }),
        )
      }
    }
  }
  return overlays
}

function addOverlays(overlays: any[]): void {
  if (!mapInstance || overlays.length === 0) return
  try {
    mapInstance.add(overlays)
  } catch {
    for (const overlay of overlays) {
      try {
        mapInstance.add(overlay)
      } catch {
        /* 单个覆盖物失败不阻塞其他覆盖物 */
      }
    }
  }
}

function removeOverlays(overlays: any[]): void {
  if (!mapInstance || overlays.length === 0) return
  try {
    mapInstance.remove(overlays)
  } catch {
    for (const overlay of overlays) {
      try {
        mapInstance.remove(overlay)
      } catch {
        /* ignore */
      }
    }
  }
}

function removeLayerOverlays(layerId: string): void {
  const overlays = overlayGroups.get(layerId)
  if (overlays) removeOverlays(overlays)
  overlayGroups.delete(layerId)
  builtRefs.delete(layerId)
}

function syncOverlays(): void {
  if (!mapInstance || !amapApi) return
  const desired = new Map(visibleLayers.value.map((layer) => [layer.layerId, layer]))
  for (const layerId of [...overlayGroups.keys()]) {
    if (!desired.has(layerId)) removeLayerOverlays(layerId)
  }
  for (const [layerId, layer] of desired) {
    const selectedId = layerId === 'candidates' ? mapStore.selectedCandidateId : null
    const built = builtRefs.get(layerId)
    if (built && built.payload === layer && built.selectedId === selectedId) continue
    removeLayerOverlays(layerId)
    try {
      const overlays = buildLayerOverlays(layer, selectedId)
      addOverlays(overlays)
      overlayGroups.set(layerId, overlays)
      builtRefs.set(layerId, { payload: layer, selectedId })
    } catch (error) {
      console.warn(`[AMap] 图层 ${layerId} 渲染失败`, error)
    }
  }
  renderedLayerIds.value = [...overlayGroups.keys()]
}

watch(
  visibleLayers,
  () => {
    syncOverlays()
  },
  { immediate: true },
)
watch(
  () => mapStore.selectedCandidateId,
  () => syncOverlays(),
)

// ------------------------------------------------------------------ tooltip
function hideTooltip(): void {
  hoverTooltip.value = null
}

function showMarkerTooltip(marker: any, layerId: string, featureProps: Record<string, any>): void {
  if (!mapInstance || !containerRef.value) return
  let px = 0
  let py = 0
  try {
    const position = marker.getPosition()
    const pixel = mapInstance.lngLatToContainer(position)
    px = Number(typeof pixel.getX === 'function' ? pixel.getX() : pixel.x) || 0
    py = Number(typeof pixel.getY === 'function' ? pixel.getY() : pixel.y) || 0
  } catch {
    px = 0
    py = 0
  }
  const width = containerRef.value.clientWidth || 800
  const height = containerRef.value.clientHeight || 600
  let title = ''
  const lines: string[] = []
  if (layerId === 'facilities') {
    title = featureProps.name || '药店 POI'
    if (featureProps.address) lines.push(String(featureProps.address))
    if (featureProps.typecode) lines.push(`typecode ${featureProps.typecode}`)
  } else if (layerId === 'candidates') {
    title = `${featureProps.candidateId} · 单点评分第 ${featureProps.rank} 名`
    lines.push(`评分 ${Number(featureProps.score).toFixed(4)}`)
    lines.push(
      featureProps.selectedByOptimization
        ? `★ MCLP 组合优化选中（标记 #${featureProps.optimizationRank}，非优先级）`
        : '未入选 MCLP 组合优化推荐集',
    )
    lines.push(`若单独新增可覆盖代理需求权重 ${Number(featureProps.estimatedNewDemandWeight ?? 0).toFixed(2)}`)
    lines.push('点击查看候选点详情')
  } else {
    title = layerId
  }
  hoverTooltip.value = {
    x: Math.min(width - 238, Math.max(8, px + 14)),
    y: Math.min(height - 126, Math.max(8, py + 14)),
    title,
    lines,
  }
}

function showPolylineTooltip(event: any, featureProps: Record<string, any>): void {
  if (!mapInstance || !containerRef.value) return
  const width = containerRef.value.clientWidth || 800
  const height = containerRef.value.clientHeight || 600
  let px = 0
  let py = 0
  try {
    const lnglat = event?.lnglat
    if (lnglat) {
      const pixel = mapInstance.lngLatToContainer(lnglat)
      px = Number(typeof pixel.getX === 'function' ? pixel.getX() : pixel.x) || 0
      py = Number(typeof pixel.getY === 'function' ? pixel.getY() : pixel.y) || 0
    }
  } catch {
    px = 0
    py = 0
  }
  const tooltip = slopeTooltip(featureProps)
  hoverTooltip.value = {
    x: Math.min(width - 238, Math.max(8, px + 14)),
    y: Math.min(height - 126, Math.max(8, py + 14)),
    title: tooltip.title,
    lines: tooltip.lines,
  }
}

// ------------------------------------------------------------ drawing (MouseTool)
function applyDrawMode(mode: string): void {
  if (!mouseTool) return
  try {
    mouseTool.close(true)
  } catch {
    /* ignore */
  }
  if (mode === 'rectangle' || mode === 'polygon') {
    const options = { strokeColor: '#2563eb', strokeWeight: 2, fillColor: '#2563eb', fillOpacity: 0.12, strokeStyle: 'dashed' }
    try {
      if (mode === 'rectangle') mouseTool.rectangle(options)
      else mouseTool.polygon(options)
    } catch (error) {
      console.warn('[AMap] MouseTool 启动绘制失败', error)
    }
  }
}

function setupMouseTool(): Promise<void> {
  return new Promise((resolve) => {
    if (!amapApi || !mapInstance) {
      resolve()
      return
    }
    let finished = false
    const finish = () => {
      if (finished) return
      finished = true
      window.clearTimeout(timer)
      resolve()
    }
    const timer = window.setTimeout(finish, 10000)
    try {
      amapApi.plugin(['AMap.MouseTool'], () => {
        try {
          mouseTool = new amapApi.MouseTool(mapInstance)
          mouseTool.on('draw', onMouseToolDraw)
          mouseToolReady.value = true
          applyDrawMode(mapStore.drawMode)
        } catch (error) {
          console.warn('[AMap] MouseTool 初始化失败', error)
        }
        finish()
      })
    } catch (error) {
      console.warn('[AMap] MouseTool 插件加载失败', error)
      finish()
    }
  })
}

function lngLatPair(value: any): [number, number] | null {
  if (!value) return null
  if (typeof value.getLng === 'function') return [Number(value.getLng()), Number(value.getLat())]
  if (typeof value.lng === 'number' && typeof value.lat === 'number') return [value.lng, value.lat]
  if (Array.isArray(value) && value.length >= 2) return [Number(value[0]), Number(value[1])]
  return null
}

function pathToRing(path: any): [number, number][] {
  if (!Array.isArray(path)) return []
  const points: [number, number][] = []
  for (const item of path) {
    const pair = lngLatPair(item)
    if (pair) {
      points.push(pair)
    } else if (Array.isArray(item)) {
      points.push(...pathToRing(item))
    }
  }
  return points
}

function onMouseToolDraw(event: any): void {
  const drawn = event?.obj
  if (!drawn) return
  const drawingMode = mapStore.drawMode
  let points: [number, number][] = []
  try {
    const path = typeof drawn.getPath === 'function' ? drawn.getPath() : null
    points = pathToRing(path)
  } catch {
    points = []
  }
  try {
    mouseTool?.close(true)
  } catch {
    /* ignore */
  }
  try {
    mapInstance?.remove?.(drawn)
  } catch {
    /* ignore */
  }
  if (points.length < 2) {
    showDrawNotice(drawingMode === 'rectangle' ? '矩形太小：请按住左键拖拽出更大的矩形。' : '多边形至少需要 3 个点，请重新绘制。')
    applyDrawMode(drawingMode)
    return
  }
  // 兼容部分 MouseTool 矩形返回两个对角点的情况：补齐为闭合矩形 Polygon
  if (points.length === 2) {
    const [[lng1, lat1], [lng2, lat2]] = points
    const minLng = Math.min(lng1, lng2)
    const maxLng = Math.max(lng1, lng2)
    const minLat = Math.min(lat1, lat2)
    const maxLat = Math.max(lat1, lat2)
    points = [
      [minLng, minLat],
      [maxLng, minLat],
      [maxLng, maxLat],
      [minLng, maxLat],
    ]
  }
  if (points.length < 3) {
    showDrawNotice(drawingMode === 'rectangle' ? '矩形太小：请按住左键拖拽出更大的矩形。' : '多边形至少需要 3 个不共线的点，请重新绘制。')
    applyDrawMode(drawingMode)
    return
  }
  const [firstLng, firstLat] = points[0]!
  const [lastLng, lastLat] = points[points.length - 1]!
  if (firstLng !== lastLng || firstLat !== lastLat) points.push([firstLng, firstLat])
  const ring = points.map(([lng, lat]) => [Number(lng.toFixed(8)), Number(lat.toFixed(8))])
  if (!polygonHasArea(ring)) {
    showDrawNotice(drawingMode === 'rectangle' ? '矩形太小或未拖拽：请按住左键拖拽出有效矩形。' : '多边形无效：至少需要 3 个不重合且不共线的点。')
    applyDrawMode(drawingMode)
    return
  }
  drawNotice.value = null
  mapStore.setDrawMode('browse')
  // MouseTool 输出为高德 GCJ-02；显式声明 coordinateSystem 为 GCJ02，由后端执行专用偏移转换
  void regionStore.resolveDrawing({ type: 'Polygon', coordinates: [ring] }, 'GCJ02')
}

function showDrawNotice(text: string): void {
  drawNotice.value = text
  if (drawNoticeTimer !== null) window.clearTimeout(drawNoticeTimer)
  drawNoticeTimer = window.setTimeout(() => {
    drawNotice.value = null
    drawNoticeTimer = null
  }, 4000)
}

function cancelDrawing(): void {
  try {
    mouseTool?.close(true)
  } catch {
    /* ignore */
  }
  mapStore.setDrawMode('browse')
}

function pickMode(mode: 'browse' | 'rectangle' | 'polygon'): void {
  hideTooltip()
  mapStore.setDrawMode(mode)
}

function showMapContextMenu(event: MouseEvent, action: 'cancel-drawing' | 'clear-selection'): void {
  const rect = rootRef.value?.getBoundingClientRect()
  if (!rect) return
  mapContextMenu.value = {
    action,
    x: Math.max(4, Math.min(event.clientX - rect.left, Math.max(4, rect.width - 92))),
    y: Math.max(4, Math.min(event.clientY - rect.top, Math.max(4, rect.height - 48))),
  }
}

function onMapContextMenu(event: MouseEvent): void {
  if (mapStore.drawMode !== 'browse') {
    showMapContextMenu(event, 'cancel-drawing')
    return
  }
  if (agentStore.parsing || agentStore.starting) return
  const taskFinished = Boolean(taskStore.result) || ['COMPLETED', 'FAILED', 'CANCELLED'].includes(String(taskStore.task?.status || ''))
  if (!regionStore.current && !agentStore.draft?.regionResolved && !taskFinished) return
  showMapContextMenu(event, 'clear-selection')
}

function clearSelectionFromContext(): void {
  hideTooltip()
  regionStore.clear()
  mapStore.selectCandidate(null)
  agentStore.clearRegionSelection()
  const taskFinished = Boolean(taskStore.result) || ['COMPLETED', 'FAILED', 'CANCELLED'].includes(String(taskStore.task?.status || ''))
  if (taskFinished) {
    // Completed result layers/task must also be cleared; otherwise right-click looks
    // like a no-op because the old result remains rendered over the workspace.
    taskStore.resetAll()
    if (router.currentRoute.value.name === 'task') void router.replace({ name: 'workspace' })
  }
}

function onContextMenuAction(): void {
  const action = mapContextMenu.value?.action
  mapContextMenu.value = null
  if (action === 'cancel-drawing') cancelDrawing()
  else if (action === 'clear-selection') clearSelectionFromContext()
}

function onGlobalPointerDown(event: PointerEvent): void {
  if (mapContextMenu.value && !(event.target as Element | null)?.closest?.('.map-context-menu')) {
    mapContextMenu.value = null
  }
}

function onWindowKeyDown(event: KeyboardEvent): void {
  const target = event.target as HTMLElement | null
  if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
  if (mapContextMenu.value) {
    if (event.key === 'Escape') {
      event.preventDefault()
      mapContextMenu.value = null
    }
    return
  }
  if (mapStore.drawMode !== 'browse' && event.key === 'Escape') {
    event.preventDefault()
    cancelDrawing()
  }
}

// ------------------------------------------------------------ view / fit / zoom
function fitToContent(): void {
  const bbox = preferredBbox()
  if (!bbox || !mapInstance || !amapApi) return
  try {
    const sw = wgs84ToGcj02(bbox[0], bbox[1])
    const ne = wgs84ToGcj02(bbox[2], bbox[3])
    const bounds = new amapApi.Bounds(new amapApi.LngLat(sw[0], sw[1]), new amapApi.LngLat(ne[0], ne[1]))
    mapInstance.setBounds(bounds)
  } catch (error) {
    console.warn('[AMap] 适应范围失败', error)
  }
}

function formatAccuracy(accuracyMeters: number): string {
  if (!Number.isFinite(accuracyMeters) || accuracyMeters <= 0) return ''
  return accuracyMeters >= 1000 ? `${(accuracyMeters / 1000).toFixed(1)} km` : `±${Math.round(accuracyMeters)} m`
}

/** 应用一个定位结果；若后到结果更精确（accuracy 更小）则更新地图、蓝色圆点与精度圈。 */
function applyLocatedPosition(lng: number, lat: number, accuracyMeters: number): void {
  if (unmounted || !mapInstance || regionStore.current || taskStore.result || mapStore.focusLocation) return
  const accuracy = Number.isFinite(accuracyMeters) && accuracyMeters > 0 ? accuracyMeters : 0
  // 精度未知（0）不能覆盖已有的精确结果；更差的结果不更新
  if (bestUserAccuracy < Number.POSITIVE_INFINITY && (accuracy <= 0 || accuracy >= bestUserAccuracy)) return
  try {
    mapInstance.setZoomAndCenter(15.3, [lng, lat])
    try {
      userLocationMarker?.setMap?.(null)
      userAccuracyCircle?.setMap?.(null)
    } catch {
      /* ignore */
    }
    const accuracyText = formatAccuracy(accuracy)
    const label = accuracyText ? `我的位置 · 约 ${accuracyText}` : '我的位置'
    // 当前位置蓝色圆点 + 精度范围圈（样式使用内联，避免 Vue scoped CSS 无法作用于 AMap 动态 DOM）
    const content = [
      '<div style="position:relative;width:14px;height:14px;">',
      '<span style="position:absolute;left:-7px;top:-7px;width:28px;height:28px;border-radius:50%;background:rgba(37,99,235,0.18);"></span>',
      '<span style="position:relative;display:block;width:12px;height:12px;margin:1px;border-radius:50%;background:#2563eb;border:2px solid #ffffff;box-sizing:border-box;box-shadow:0 0 0 1px rgba(37,99,235,0.8),0 2px 6px rgba(0,0,0,0.32);"></span>',
      `<span style="position:absolute;left:18px;top:-4px;white-space:nowrap;font-size:11px;font-weight:600;color:#1d4ed8;background:rgba(255,255,255,0.92);border:1px solid #bfdbfe;border-radius:999px;padding:1px 6px;line-height:16px;box-shadow:0 1px 4px rgba(0,0,0,0.12);">${label}</span>`,
      '</div>',
    ].join('')
    userLocationMarker = new amapApi.Marker({
      position: [lng, lat],
      map: mapInstance,
      anchor: 'center',
      title: label,
      zIndex: 200,
      content,
    })
    if (accuracy > 0) {
      try {
        userAccuracyCircle = new amapApi.Circle({
          map: mapInstance,
          center: [lng, lat],
          radius: accuracy,
          strokeColor: '#2563eb',
          strokeWeight: 1,
          strokeOpacity: 0.55,
          fillColor: '#3b82f6',
          fillOpacity: 0.12,
          zIndex: 120,
          bubble: true,
        })
      } catch {
        userAccuracyCircle = null
      }
    }
    bestUserAccuracy = accuracy
    userAccuracy.value = accuracy
    zoomLevel.value = 15.3
    userLocated.value = true
  } catch (error) {
    console.warn('[AMap] 定位当前位置失败', error)
  }
}

/**
 * 初次进入且还没有分析区域/结果时，尝试把浏览器 Geolocation 结果定位到地图。
 * 仅使用浏览器原生 API（WGS84 → GCJ02 后显示）；禁止使用高德定位插件/IP 定位，
 * 避免桌面端在浏览器定位失败时用 IP 粗位置冒充设备位置。失败由 geolocationStore 给出明确错误。
 */
function hasInitialMapContext(): boolean {
  return Boolean(
    regionStore.current ||
      taskStore.result ||
      taskStore.taskId ||
      taskStore.loading ||
      taskStore.loadingResult ||
      mapStore.focusLocation ||
      (geolocationStore.selectedLocation && geolocationStore.selectedLocation.source !== 'BROWSER_GPS'),
  )
}

function showDefaultBeijingView(): void {
  if (!mapInstance) return
  const [lng, lat] = wgs84ToGcj02(DEFAULT_MAP_LOCATION.longitude, DEFAULT_MAP_LOCATION.latitude)
  try {
    mapInstance.setZoomAndCenter(11.5, [lng, lat])
  } catch {
    /* ignore */
  }
  zoomLevel.value = 11.5
  defaultViewShown.value = true
}

async function locateInitialPosition(): Promise<void> {
  // Always request browser location permission on initial entry/refresh. Restored
  // explicit region/task/focus context still wins after the permission result.
  initialLocationPending.value = true
  bestUserAccuracy = Number.POSITIVE_INFINITY
  try {
    const location = await geolocationStore.ensurePosition(10000)
    if (unmounted) return
    if (!location) {
      if (!hasInitialMapContext()) showDefaultBeijingView()
      return
    }
    if (hasInitialMapContext()) return
    geolocationStore.selectBrowserGps(location, { onlyIfNoSelection: true })
    const [lng, lat] = wgs84ToGcj02(location.longitude, location.latitude)
    applyLocatedPosition(lng, lat, location.accuracy)
    defaultViewShown.value = false
  } finally {
    initialLocationPending.value = false
  }
}

function applyFocusLocation(): void {
  const focus = mapStore.focusLocation
  if (!focus) {
    try {
      focusLocationMarker?.setMap?.(null)
    } catch {
      /* ignore */
    }
    focusLocationMarker = null
    return
  }
  if (!mapInstance || !amapApi) return
  const [lng, lat] = wgs84ToGcj02(focus.longitude, focus.latitude)
  mapInstance.setZoomAndCenter(Number.isFinite(focus.zoom) ? focus.zoom : 16, [lng, lat])
  try {
    focusLocationMarker?.setMap?.(null)
  } catch {
    /* ignore */
  }
  const element = document.createElement('div')
  element.className = 'amap-focus-location-marker'
  element.setAttribute('data-map-focus-location', 'true')
  element.style.cssText = 'position:relative;width:14px;height:18px;'
  const dot = document.createElement('span')
  dot.style.cssText = 'position:absolute;left:1px;top:1px;width:12px;height:12px;border-radius:50%;background:#1e5a54;border:2px solid #fff;box-sizing:border-box;box-shadow:0 0 0 1px #1e5a54;'
  const pointer = document.createElement('span')
  pointer.style.cssText = 'position:absolute;left:5px;top:11px;width:4px;height:7px;background:#1e5a54;transform:rotate(45deg);'
  const label = document.createElement('span')
  label.style.cssText = 'position:absolute;left:18px;top:-2px;white-space:nowrap;font-size:11px;font-weight:600;color:#173f3a;background:rgba(251,250,246,.96);border:1px solid #b8c9c3;padding:1px 6px;line-height:17px;'
  label.textContent = focus.locationName
  element.append(dot, pointer, label)
  focusLocationMarker = new amapApi.Marker({
    position: [lng, lat],
    map: mapInstance,
    anchor: 'bottom-center',
    title: focus.locationName,
    zIndex: 220,
    content: element,
  })
}

watch(() => mapStore.focusLocation, () => applyFocusLocation())

function zoomBy(factor: number): void {
  if (!mapInstance) return
  try {
    const current = Number(mapInstance.getZoom()) || 14.5
    // 与内置矢量地图的缩放倍率保持一致（1.45 ≈ 0.54 个缩放级别）
    mapInstance.setZoom(current + Math.log2(factor))
  } catch {
    /* ignore */
  }
}

function onMapMouseMove(event: any): void {
  try {
    const lngLat = event?.lnglat
    if (!lngLat) return
    const lng = typeof lngLat.getLng === 'function' ? lngLat.getLng() : lngLat.lng
    const lat = typeof lngLat.getLat === 'function' ? lngLat.getLat() : lngLat.lat
    if (Number.isFinite(lng) && Number.isFinite(lat)) cursorLngLat.value = gcj02ToWgs84(Number(lng), Number(lat))
  } catch {
    cursorLngLat.value = null
  }
}

function onMapMouseOut(): void {
  cursorLngLat.value = null
}

function onZoomEnd(): void {
  try {
    zoomLevel.value = Number(mapInstance?.getZoom()) || zoomLevel.value
  } catch {
    /* ignore */
  }
}

const cursorText = computed(() => {
  if (!cursorLngLat.value) return '移动光标查看经纬度（内部 WGS84 口径）'
  const [lng, lat] = cursorLngLat.value
  return `光标 WGS84：${Math.abs(lng).toFixed(5)}°${lng >= 0 ? 'E' : 'W'}，${Math.abs(lat).toFixed(5)}°${lat >= 0 ? 'N' : 'S'}`
})

const showMapLoading = computed(() => taskStore.loading || (taskStore.loadingResult && !taskStore.result && !regionStore.current))

watch(
  () => regionStore.current?.regionId,
  () => {
    void nextTick(() => fitToContent())
  },
)
watch(
  () => taskStore.result?.taskId,
  () => {
    if (taskStore.result) void nextTick(() => fitToContent())
  },
)
watch(
  () => mapStore.fitRequest,
  () => fitToContent(),
)
watch(
  () => mapStore.drawMode,
  (mode) => {
    hideTooltip()
    if (mode === 'browse') {
      try {
        mouseTool?.close(true)
      } catch {
        /* ignore */
      }
      cursorLngLat.value = null
    }
    applyDrawMode(mode)
  },
)

// ----------------------------------------------------------------- lifecycle
async function initMap(): Promise<void> {
  const api = await loadAmapJsApi(props.amapKey, props.securityCode)
  if (unmounted) return
  if (!containerRef.value) throw new Error('高德地图容器尚未挂载')
  amapApi = api
  const [defaultLng, defaultLat] = wgs84ToGcj02(DEFAULT_MAP_LOCATION.longitude, DEFAULT_MAP_LOCATION.latitude)
  mapInstance = new api.Map(containerRef.value, {
    viewMode: '2D',
    zoom: 11.5,
    center: [defaultLng, defaultLat],
    mapStyle: 'amap://styles/whitesmoke',
    resizeEnable: true,
    showLabel: true,
  })
  mapInstance.on('mousemove', onMapMouseMove)
  mapInstance.on('mouseout', onMapMouseOut)
  mapInstance.on('zoomend', onZoomEnd)
  try {
    zoomLevel.value = Number(mapInstance.getZoom()) || 11.5
  } catch {
    /* ignore */
  }
  await nextTick()
  if (unmounted) return
  ready.value = true
  syncOverlays()
  fitToContent()
  applyFocusLocation()
  await setupMouseTool()
  try {
    mapInstance?.resize?.()
  } catch {
    /* ignore */
  }
  locateInitialPosition()
}

onMounted(() => {
  window.addEventListener('keydown', onWindowKeyDown)
  window.addEventListener('pointerdown', onGlobalPointerDown)
  if (typeof ResizeObserver !== 'undefined' && rootRef.value) {
    resizeObserver = new ResizeObserver(() => {
      try {
        mapInstance?.resize?.()
      } catch {
        /* ignore */
      }
    })
    resizeObserver.observe(rootRef.value)
  }
  initMap().catch((error) => {
    emit('fallback', errorMessage(error))
  })
})

onBeforeUnmount(() => {
  unmounted = true
  window.removeEventListener('keydown', onWindowKeyDown)
  window.removeEventListener('pointerdown', onGlobalPointerDown)
  if (drawNoticeTimer !== null) window.clearTimeout(drawNoticeTimer)
  resizeObserver?.disconnect()
  resizeObserver = null
  overlayGroups.clear()
  builtRefs.clear()
  try {
    userLocationMarker?.setMap?.(null)
  } catch {
    /* ignore */
  }
  try {
    userAccuracyCircle?.setMap?.(null)
  } catch {
    /* ignore */
  }
  userLocationMarker = null
  userAccuracyCircle = null
  try {
    focusLocationMarker?.setMap?.(null)
  } catch {
    /* ignore */
  }
  focusLocationMarker = null
  try {
    mouseTool?.close(true)
  } catch {
    /* ignore */
  }
  mouseTool = null
  try {
    mapInstance?.destroy?.()
  } catch {
    /* ignore */
  }
  mapInstance = null
  amapApi = null
})
</script>

<template>
  <div
    ref="rootRef"
    class="map-root amap-root"
    :class="[`draw-${mapStore.drawMode}`]"
    :data-ready="ready ? 'true' : 'false'"
    :data-geolocated="userLocated ? 'true' : 'false'"
    :data-default-location="defaultViewShown ? 'beijing' : ''"
    :data-user-accuracy="userAccuracy ? Math.round(userAccuracy) : ''"
    :data-rendered-layers="renderedLayerIds.join(',')"
    @contextmenu.prevent="onMapContextMenu($event)"
  >
    <div ref="containerRef" class="amap-container" aria-label="高德地图 JS API 2.0 底图（GCJ-02 显示）"></div>

    <!-- 左上工具栏 -->
    <div class="map-toolbar card">
      <div class="tool-group">
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'browse' }" type="button" title="浏览：高德底图拖拽平移 / 滚轮缩放 / 点击候选点；右键取消已选区域" @click="pickMode('browse')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 3v7l2.2-2 2 4.5 2-.9-2-4.4h3L6 3Z" stroke-linejoin="round" /></svg>
          浏览
        </button>
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'rectangle' }" type="button" title="绘制矩形区域（高德 MouseTool）；右键取消绘制" @click="pickMode('rectangle')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3.5" y="5" width="13" height="10" rx="1" /></svg>
          矩形
        </button>
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'polygon' }" type="button" title="逐点绘制多边形区域（高德 MouseTool）；右键取消绘制" @click="pickMode('polygon')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 14 6 5l8-1 3 7-6 5-7-2Z" /></svg>
          多边形
        </button>
      </div>
      <template v-if="mapStore.drawMode === 'polygon'">
        <span class="tool-divider"></span>
        <span class="tool-hint">{{ mouseToolReady ? '单击添加顶点，双击结束（至少 3 点）；右键取消绘制' : '绘制工具加载中…' }}</span>
      </template>
      <template v-else-if="mapStore.drawMode === 'rectangle'">
        <span class="tool-divider"></span>
        <span class="tool-hint">{{ mouseToolReady ? '按住左键拖拽矩形，释放完成；右键取消绘制' : '绘制工具加载中…' }}</span>
      </template>
      <template v-else>
        <span class="tool-divider"></span>
        <button class="btn btn-sm btn-ghost" type="button" title="适应到当前区域范围" @click="fitToContent">适应范围</button>
      </template>
    </div>
    <div v-if="drawNotice" class="draw-notice" role="status" data-testid="draw-notice">{{ drawNotice }}</div>

    <LayerControl />

    <!-- 图例 -->
    <div v-if="legendItems.length" class="map-legend card">
      <div class="legend-title">图例</div>
      <div v-for="item in legendItems" :key="item.label" class="legend-row">
        <span class="legend-swatch" :class="`legend-shape-${item.shape}`" :style="{ '--c': item.color }"></span>
        <span>{{ item.label }}</span>
      </div>
      <div class="legend-note">高德 JS API 2.0 · GCJ-02 底图显示</div>
    </div>

    <!-- 右下缩放控件 -->
    <div class="zoom-controls card">
      <button type="button" title="放大" @click="zoomBy(1.45)">+</button>
      <button type="button" title="缩小" @click="zoomBy(1 / 1.45)">−</button>
      <button type="button" title="适应当前区域范围" class="zoom-fit" @click="fitToContent">
        <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4" /></svg>
      </button>
    </div>

    <!-- 底部状态栏（左侧留出高德 Logo 位置） -->
    <div class="map-status">
      <span class="status-coord mono">{{ cursorText }}</span>
      <span class="status-right">
        <span class="mono">zoom {{ zoomLevel.toFixed(1) }}</span>
        <span class="status-attribution">高德底图 GCJ-02 · 已纠偏叠加 · © 高德地图</span>
      </span>
    </div>

    <!-- 特征悬浮提示 -->
    <div v-if="hoverTooltip" class="map-tooltip" :style="{ left: `${hoverTooltip.x}px`, top: `${hoverTooltip.y}px` }">
      <div class="tooltip-title">{{ hoverTooltip.title }}</div>
      <div v-for="(line, index) in hoverTooltip.lines" :key="index" class="tooltip-line">{{ line }}</div>
    </div>
    <div
      v-if="mapContextMenu"
      class="map-context-menu card"
      role="menu"
      data-testid="map-context-menu"
      :style="{ left: `${mapContextMenu.x}px`, top: `${mapContextMenu.y}px` }"
      @pointerdown.stop
      @contextmenu.prevent
    >
      <button type="button" role="menuitem" class="map-context-item" data-testid="map-cancel-action" @click="onContextMenuAction">取消</button>
    </div>

    <!-- 空状态 / 加载状态 -->
    <div v-if="initialLocationPending" class="map-initial-loading" data-testid="map-initial-loading" role="status">
      <span class="spinner"></span>
      <span>正在请求当前位置…</span>
    </div>
    <div v-else-if="showMapLoading || !ready" class="map-loading">
      <span class="spinner"></span>
      <span>{{ !ready ? '正在初始化高德地图 JS API 2.0…' : taskStore.loading ? '正在查询任务…' : '正在加载任务结果与图层…' }}</span>
    </div>
    <div v-if="defaultViewShown" class="map-default-hint" data-testid="map-default-location" role="status">
      未获得定位权限，默认地图位置：北京
    </div>
    <div v-if="taskStore.result && !mapStore.isVisible('coverage') && !mapStore.isVisible('facilities') && !mapStore.isVisible('candidates')" class="map-hidden-hint">
      核心结果图层均已隐藏，可在右上角「图层控制」中重新勾选。
    </div>
  </div>
</template>

<!-- 高德 Marker content 是 JS 动态插入的 DOM，需要非 scoped 样式 -->
<style>
.cdb-amap-facility {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: #dc2626;
  border: 1.6px solid #ffffff;
  box-sizing: border-box;
  box-shadow: 0 1px 3px rgba(127, 29, 29, 0.45);
  cursor: help;
}
.cdb-amap-candidate {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #f59e0b;
  border: 1.5px solid #ffffff;
  box-sizing: border-box;
  box-shadow: 0 1px 3px rgba(120, 53, 15, 0.45);
  cursor: pointer;
  transition: transform 0.12s ease;
}
.cdb-amap-candidate:hover {
  transform: scale(1.25);
}
.cdb-amap-candidate.picked {
  width: 18px;
  height: 18px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #059669;
  border: 2px solid #ffffff;
  box-shadow: 0 2px 5px rgba(6, 95, 70, 0.55);
  color: #ffffff;
  font-size: 9.5px;
  font-weight: 800;
  line-height: 1;
  font-family: Consolas, 'Cascadia Mono', monospace;
}
.cdb-amap-candidate.picked span {
  line-height: 1;
  pointer-events: none;
}
.cdb-amap-candidate.active {
  box-shadow:
    0 0 0 4px rgba(37, 99, 235, 0.35),
    0 2px 5px rgba(6, 95, 70, 0.45);
}
</style>

<style scoped>
.map-initial-loading {
  position: absolute;
  inset: 0;
  z-index: 200;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  background: #f4f7fb;
  color: var(--text-2);
  font-size: 12px;
}
.map-context-menu {
  position: absolute;
  z-index: 300;
  min-width: 72px;
  padding: 4px;
  border-radius: 7px;
  box-shadow: var(--shadow);
}
.map-context-item {
  display: block;
  width: 100%;
  padding: 6px 14px;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.map-context-item:hover {
  background: #fee2e2;
  color: #b91c1c;
}
.draw-notice {
  position: absolute;
  left: 12px;
  top: 52px;
  z-index: 30;
  max-width: 320px;
  padding: 6px 11px;
  border: 1px solid #fcd34d;
  border-radius: 8px;
  background: #fffbeb;
  color: #92400e;
  font-size: 11px;
  box-shadow: var(--shadow-sm);
}
.map-default-hint {
  position: absolute;
  right: 12px;
  bottom: 12px;
  z-index: 16;
  padding: 4px 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.94);
  border: 1px solid #cbd5e1;
  color: #475569;
  font-size: 11px;
  box-shadow: var(--shadow-sm);
  pointer-events: none;
}
.map-root {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 300px;
  overflow: hidden;
  background: #f4f7fb;
  isolation: isolate;
}
.amap-container {
  position: absolute;
  inset: 0;
  z-index: 0;
  width: 100%;
  height: 100%;
  background: #f4f7fb;
}

/* 工具栏（与内置矢量地图一致的界面样式） */
.map-toolbar {
  position: absolute;
  top: 12px;
  left: 12px;
  z-index: 8;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 7px;
  box-shadow: var(--shadow);
  background: rgba(255, 255, 255, 0.97);
  flex-wrap: wrap;
  max-width: calc(100% - 276px);
}
.tool-group {
  display: flex;
  gap: 2px;
}
.tool-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 9px;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 6px;
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
  white-space: nowrap;
}
.tool-btn:hover {
  background: #f1f5f9;
}
.tool-btn.active {
  background: var(--primary-soft);
  color: var(--primary-600);
  border-color: #bfdbfe;
}
.tool-divider {
  width: 1px;
  height: 18px;
  background: var(--border);
  flex: none;
}
.tool-hint {
  font-size: 11px;
  color: #475569;
  white-space: nowrap;
  padding: 0 2px;
}

/* 图例 */
.map-legend {
  position: absolute;
  left: 12px;
  bottom: 38px;
  z-index: 6;
  padding: 8px 10px;
  background: rgba(255, 255, 255, 0.95);
  backdrop-filter: blur(6px);
  box-shadow: var(--shadow);
  max-width: 230px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.legend-title {
  font-size: 11px;
  font-weight: 700;
  color: var(--text-2);
  margin-bottom: 1px;
}
.legend-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 10.5px;
  color: #475569;
  line-height: 1.35;
}
.legend-swatch {
  width: 13px;
  height: 11px;
  flex: none;
  display: inline-block;
  --c: #64748b;
}
.legend-shape-polygon {
  border: 1.5px solid var(--c);
  background: color-mix(in srgb, var(--c) 22%, transparent);
  border-radius: 2px;
}
.legend-shape-line {
  height: 3px;
  background: var(--c);
  border-radius: 2px;
}
.legend-shape-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--c);
  border: 1.5px solid #ffffff;
  box-shadow: 0 0 0 1px var(--c);
  margin: 0 2px;
}
.legend-shape-ring {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  border: 2.5px solid var(--c);
  background: #ffffff;
  margin: 0 1.5px;
}
.legend-note {
  margin-top: 3px;
  padding-top: 4px;
  border-top: 1px dashed var(--border);
  font-size: 9.5px;
  color: #94a3b8;
}

/* 缩放控件 */
.zoom-controls {
  position: absolute;
  right: 12px;
  bottom: 38px;
  z-index: 7;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: var(--shadow);
}
.zoom-controls button {
  width: 32px;
  height: 32px;
  border: none;
  border-bottom: 1px solid var(--border);
  background: rgba(255, 255, 255, 0.96);
  font-size: 17px;
  line-height: 1;
  color: #334155;
  display: grid;
  place-items: center;
}
.zoom-controls button:last-child {
  border-bottom: none;
}
.zoom-controls button:hover {
  background: #f1f5f9;
  color: var(--primary-600);
}

/* 底栏：左侧留出高德 Logo 区域 */
.map-status {
  position: absolute;
  left: 168px;
  right: 0;
  bottom: 0;
  height: 28px;
  z-index: 7;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 10px 0 12px;
  background: rgba(255, 255, 255, 0.94);
  border-top: 1px solid var(--border);
  border-left: 1px solid var(--border);
  border-top-left-radius: 8px;
  font-size: 10.5px;
  color: #64748b;
  white-space: nowrap;
  overflow: hidden;
}
.status-coord {
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.status-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}
.status-attribution {
  color: #64748b;
}

/* 悬浮提示 */
.map-tooltip {
  position: absolute;
  z-index: 15;
  max-width: 226px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.93);
  color: #f8fafc;
  box-shadow: 0 10px 24px -10px rgba(15, 23, 42, 0.55);
  pointer-events: none;
  font-size: 11px;
  line-height: 1.55;
}
.tooltip-title {
  font-weight: 700;
  font-size: 11.5px;
  margin-bottom: 2px;
}
.tooltip-line {
  color: #cbd5e1;
  word-break: break-word;
}

/* 空状态 */
.map-empty {
  position: absolute;
  inset: 0;
  z-index: 4;
  display: grid;
  place-items: center;
  padding: 24px;
  pointer-events: none;
}
.empty-panel {
  max-width: 430px;
  padding: 24px 26px;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
  box-shadow: var(--shadow);
  background: rgba(255, 255, 255, 0.95);
}
.empty-icon {
  width: 48px;
  height: 48px;
  border-radius: 14px;
  background: var(--primary-soft);
  color: var(--primary);
  display: grid;
  place-items: center;
  margin-bottom: 2px;
}
.empty-panel strong {
  font-size: 15px;
  color: var(--text);
}
.empty-panel p {
  font-size: 12px;
  color: var(--text-2);
  line-height: 1.6;
}
.empty-panel ul {
  margin: 2px 0 0 16px;
  padding: 0;
  font-size: 11px;
  color: var(--muted);
  line-height: 1.8;
}
.map-loading {
  position: absolute;
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 8px;
  background: rgba(255, 255, 255, 0.95);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 8px 16px;
  font-size: 12px;
  color: var(--text-2);
  box-shadow: var(--shadow);
  white-space: nowrap;
}
.map-hidden-hint {
  position: absolute;
  left: 50%;
  top: 62px;
  transform: translateX(-50%);
  z-index: 5;
  background: rgba(255, 251, 235, 0.96);
  border: 1px solid #fde68a;
  color: #92400e;
  border-radius: 999px;
  padding: 5px 12px;
  font-size: 11px;
  white-space: nowrap;
}

@media (max-width: 720px) {
  .map-legend {
    max-width: 170px;
    bottom: 34px;
    padding: 6px 8px;
    gap: 2px;
  }
  .legend-note,
  .status-attribution {
    display: none;
  }
  .map-toolbar {
    max-width: calc(100% - 24px);
    right: 12px;
  }
  .map-status {
    left: 0;
  }
}
</style>
