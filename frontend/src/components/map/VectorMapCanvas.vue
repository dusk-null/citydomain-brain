<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import type { GeoJSONGeometry, LayerPayload } from '@/api/types'
import { useAgentStore } from '@/stores/agent'
import { useGeolocationStore } from '@/stores/geolocation'
import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { useTaskStore } from '@/stores/task'
import { slopeColor, slopeTooltip } from '@/utils/slope'
import { DEFAULT_MAP_LOCATION } from '@/utils/mapDefaults'
import { polygonHasArea } from '@/utils/mapDrawing'

import { useMapLayers } from '@/composables/useMapLayers'

import LayerControl from './LayerControl.vue'

interface ScreenPoint {
  x: number
  y: number
}
interface RenderPolygon {
  key: string
  d: string
  props: Record<string, any>
  layerId: string
  selected: boolean
}
interface RenderLine {
  key: string
  d: string
  props: Record<string, any>
  layerId: string
}
interface RenderPoint {
  key: string
  x: number
  y: number
  props: Record<string, any>
  layerId: string
  /** 用户当前点击/高亮选中的候选点 */
  selected: boolean
  /** 是否为 MCLP 组合优化选中的推荐候选点 */
  picked: boolean
}
interface RenderLayer {
  layer: LayerPayload
  polygons: RenderPolygon[]
  lines: RenderLine[]
  points: RenderPoint[]
}

const mapStore = useMapStore()
const router = useRouter()
const geolocationStore = useGeolocationStore()
const regionStore = useRegionStore()
const taskStore = useTaskStore()
const agentStore = useAgentStore()
const { visibleLayers, legendItems, preferredBbox } = useMapLayers()

const rootRef = ref<HTMLDivElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const width = ref(800)
const height = ref(600)
const center = reactive({ x: 0.816, y: 0.436 })
const scale = ref(8_000_000)
const userHasMoved = ref(false)
const userLocated = ref(false)
const initialLocationPending = ref(false)
const defaultViewShown = ref(false)
const mapContextMenu = ref<{ x: number; y: number; action: 'cancel-drawing' | 'clear-selection' } | null>(null)
const drawNotice = ref<string | null>(null)
let drawNoticeTimer: number | null = null
const userLocation = ref<[number, number] | null>(null)
const userAccuracy = ref(0)
const panning = ref(false)
const draggingRect = ref(false)
let panStart: ScreenPoint | null = null
let panCenter: ScreenPoint | null = null
let resizeObserver: ResizeObserver | null = null

const MIN_SCALE = 64
const MAX_SCALE = 2 ** 32

const draftPolygon = ref<Array<[number, number]>>([])
const rectStart = ref<[number, number] | null>(null)
const rectEnd = ref<[number, number] | null>(null)
const cursorLngLat = ref<[number, number] | null>(null)
const hoverTooltip = ref<{ x: number; y: number; title: string; lines: string[] } | null>(null)

// ----------------------------------------------------------- map projection
function lngLatToWorld(lng: number, lat: number): ScreenPoint {
  const x = (lng + 180) / 360
  const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat))
  const s = Math.sin((clampedLat * Math.PI) / 180)
  const y = 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)
  return { x, y }
}

function worldToLngLat(wx: number, wy: number): [number, number] {
  const lng = wx * 360 - 180
  const lat = (2 * Math.atan(Math.exp((0.5 - wy) * 2 * Math.PI)) - Math.PI / 2) * (180 / Math.PI)
  return [lng, lat]
}

function worldToScreen(w: ScreenPoint): ScreenPoint {
  return {
    x: (w.x - center.x) * scale.value + width.value / 2,
    y: (w.y - center.y) * scale.value + height.value / 2,
  }
}

function lngLatToScreen(lng: number, lat: number): ScreenPoint {
  return worldToScreen(lngLatToWorld(lng, lat))
}

const userLocationScreen = computed<ScreenPoint | null>(() => {
  const loc = userLocation.value
  return loc ? lngLatToScreen(loc[0], loc[1]) : null
})

const userAccuracyScreenRadius = computed<number>(() => {
  const loc = userLocation.value
  const accuracy = userAccuracy.value
  if (!loc || !Number.isFinite(accuracy) || accuracy <= 0) return 0
  const metersPerWorld = Math.max(1e-9, Math.cos((loc[1] * Math.PI) / 180) * 40075016.686)
  return (accuracy / metersPerWorld) * scale.value
})

const userAccuracyLabel = computed<string>(() => {
  const accuracy = userAccuracy.value
  if (!Number.isFinite(accuracy) || accuracy <= 0) return '我的位置'
  const text = accuracy >= 1000 ? `${(accuracy / 1000).toFixed(1)} km` : `±${Math.round(accuracy)} m`
  return `我的位置 · 约 ${text}`
})

const focusLocationScreen = computed<ScreenPoint | null>(() => {
  const focus = mapStore.focusLocation
  if (!focus) return null
  const point = lngLatToScreen(focus.longitude, focus.latitude)
  return Number.isFinite(point.x) && Number.isFinite(point.y) ? point : null
})

watch(
  () => mapStore.focusLocation,
  (focus) => {
    if (!focus) return
    const world = lngLatToWorld(focus.longitude, focus.latitude)
    center.x = world.x
    center.y = world.y
    scale.value = clampScale(8_000_000 * 2 ** ((Number.isFinite(focus.zoom) ? focus.zoom : 16) - 12))
    userHasMoved.value = true
  },
  { immediate: true },
)

function screenToLngLat(sx: number, sy: number): [number, number] {
  const wx = center.x + (sx - width.value / 2) / scale.value
  const wy = center.y + (sy - height.value / 2) / scale.value
  return worldToLngLat(wx, wy)
}

function clampScale(value: number): number {
  return Math.max(MIN_SCALE, Math.min(MAX_SCALE, value))
}

function fitBounds(bbox: [number, number, number, number], padding = 56): void {
  const [minLng, minLat, maxLng, maxLat] = bbox
  if (![minLng, minLat, maxLng, maxLat].every(Number.isFinite)) return
  const sw = lngLatToWorld(minLng, minLat)
  const ne = lngLatToWorld(maxLng, maxLat)
  const worldWidth = Math.max(1e-12, Math.abs(ne.x - sw.x))
  const worldHeight = Math.max(1e-12, Math.abs(sw.y - ne.y))
  const availW = Math.max(100, width.value - padding * 2)
  const availH = Math.max(100, height.value - padding * 2)
  scale.value = clampScale(Math.min(availW / worldWidth, availH / worldHeight))
  center.x = (sw.x + ne.x) / 2
  center.y = (sw.y + ne.y) / 2
}

function fitToContent(): void {
  const bbox = preferredBbox()
  if (bbox) {
    fitBounds(bbox)
    userHasMoved.value = false
  }
}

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
  const world = lngLatToWorld(DEFAULT_MAP_LOCATION.longitude, DEFAULT_MAP_LOCATION.latitude)
  center.x = world.x
  center.y = world.y
  scale.value = clampScale(8_000_000)
  userHasMoved.value = false
  defaultViewShown.value = true
}

/** 初次进入/刷新且还没有分析区域/结果时，请求浏览器当前位置；失败则显示默认北京视图。 */
async function locateInitialPosition(): Promise<void> {
  // Request location permission on every fresh entry/refresh. If an explicit region,
  // task, map focus or non-GPS selected location is restored, its view still wins after
  // the permission result; only a plain workspace uses the GPS or Beijing fallback.
  initialLocationPending.value = true
  try {
    const location = await geolocationStore.ensurePosition(8000)
    if (!rootRef.value) return
    if (!location) {
      // Permission denied / unavailable / timeout: never keep spinning and never fake GPS.
      if (!hasInitialMapContext()) showDefaultBeijingView()
      return
    }
    if (!hasInitialMapContext()) {
      geolocationStore.selectBrowserGps(location, { onlyIfNoSelection: true })
      const world = lngLatToWorld(location.longitude, location.latitude)
      center.x = world.x
      center.y = world.y
      scale.value = clampScale(8_000_000)
      userHasMoved.value = false
      userLocation.value = [location.longitude, location.latitude]
      userAccuracy.value = location.accuracy
      userLocated.value = true
      defaultViewShown.value = false
    }
  } finally {
    initialLocationPending.value = false
  }
}

// ------------------------------------------------------------- render layers
function ringToPath(ring: any[]): string {
  let d = ''
  for (let i = 0; i < ring.length; i += 1) {
    const point = ring[i]
    if (!Array.isArray(point) || point.length < 2) continue
    const screen = lngLatToScreen(Number(point[0]), Number(point[1]))
    if (!Number.isFinite(screen.x) || !Number.isFinite(screen.y)) continue
    d += `${i === 0 ? 'M' : 'L'}${screen.x.toFixed(2)} ${screen.y.toFixed(2)} `
  }
  return d ? `${d}Z` : ''
}

function lineToPath(coords: any[]): string {
  let d = ''
  for (let i = 0; i < coords.length; i += 1) {
    const point = coords[i]
    if (!Array.isArray(point) || point.length < 2) continue
    const screen = lngLatToScreen(Number(point[0]), Number(point[1]))
    if (!Number.isFinite(screen.x) || !Number.isFinite(screen.y)) continue
    d += `${i === 0 ? 'M' : 'L'}${screen.x.toFixed(2)} ${screen.y.toFixed(2)} `
  }
  return d.trim()
}

const renderLayers = computed<RenderLayer[]>(() => {
  // 显式依赖视图状态，确保平移/缩放时重算屏幕坐标
  void center.x
  void center.y
  void scale.value
  void width.value
  void height.value
  const selectedCandidate = mapStore.selectedCandidateId
  return visibleLayers.value.map((layer) => {
    const polygons: RenderPolygon[] = []
    const lines: RenderLine[] = []
    const points: RenderPoint[] = []
    const features = layer.geojson?.features ?? []
    features.forEach((feature, index) => {
      const geometry = feature.geometry
      if (!geometry) return
      const props = feature.properties ?? {}
      const keyBase = `${layer.layerId}-${index}`
      if (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon') {
        const polygonsCoords: any[] = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates
        polygonsCoords.forEach((rings: any[], polyIndex: number) => {
          if (!Array.isArray(rings)) return
          const d = rings.map((ring: any[]) => ringToPath(ring)).filter(Boolean).join(' ')
          if (!d) return
          polygons.push({
            key: `${keyBase}-${polyIndex}`,
            d,
            props,
            layerId: layer.layerId,
            selected: layer.layerId === 'candidates' && props.candidateId === selectedCandidate,
          })
        })
      } else if (geometry.type === 'LineString' || geometry.type === 'MultiLineString') {
        const lineCoords: any[] = geometry.type === 'LineString' ? [geometry.coordinates] : geometry.coordinates
        lineCoords.forEach((coords: any[], lineIndex: number) => {
          if (!Array.isArray(coords)) return
          const d = lineToPath(coords)
          if (d) lines.push({ key: `${keyBase}-${lineIndex}`, d, props, layerId: layer.layerId })
        })
      } else if (geometry.type === 'Point') {
        const coords = geometry.coordinates
        if (!Array.isArray(coords) || coords.length < 2) return
        // 默认只标出 MCLP 推荐选中点；其余候选在右侧列表查看，点击某行时再临时高亮该点
        if (layer.layerId === 'candidates' && !props.selectedByOptimization && props.candidateId !== selectedCandidate) return
        const screen = lngLatToScreen(Number(coords[0]), Number(coords[1]))
        if (!Number.isFinite(screen.x) || !Number.isFinite(screen.y)) return
        points.push({
          key: keyBase,
          x: screen.x,
          y: screen.y,
          props,
          layerId: layer.layerId,
          selected: layer.layerId === 'candidates' && props.candidateId === selectedCandidate,
          picked: layer.layerId === 'candidates' && Boolean(props.selectedByOptimization),
        })
      }
    })
    return { layer, polygons, lines, points }
  })
})

// ------------------------------------------------------------- draft shapes
const draftPolygonScreen = computed(() => {
  void center.x
  void center.y
  void scale.value
  return draftPolygon.value.map(([lng, lat]) => lngLatToScreen(lng, lat))
})
const draftPolygonPoints = computed(() => draftPolygonScreen.value.map((p) => `${p.x},${p.y}`).join(' '))
const draftPreviewPoints = computed(() => {
  if (mapStore.drawMode !== 'polygon' || !cursorLngLat.value || draftPolygonScreen.value.length === 0) return ''
  const cursor = lngLatToScreen(cursorLngLat.value[0], cursorLngLat.value[1])
  return [...draftPolygonScreen.value, cursor].map((p) => `${p.x},${p.y}`).join(' ')
})
const rectScreen = computed(() => {
  if (!rectStart.value || !rectEnd.value) return null
  const a = lngLatToScreen(rectStart.value[0], rectStart.value[1])
  const b = lngLatToScreen(rectEnd.value[0], rectEnd.value[1])
  return {
    points: `${a.x},${a.y} ${b.x},${a.y} ${b.x},${b.y} ${a.x},${b.y}`,
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    w: Math.abs(b.x - a.x),
    h: Math.abs(b.y - a.y),
  }
})

// -------------------------------------------------------------------- events
function localPoint(event: PointerEvent | WheelEvent): ScreenPoint {
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect) return { x: 0, y: 0 }
  return { x: event.clientX - rect.left, y: event.clientY - rect.top }
}

function cancelDrawing(): void {
  draftPolygon.value = []
  rectStart.value = null
  rectEnd.value = null
  draggingRect.value = false
  panning.value = false
  mapStore.setDrawMode('browse')
}

function showDrawNotice(text: string): void {
  drawNotice.value = text
  if (drawNoticeTimer !== null) window.clearTimeout(drawNoticeTimer)
  drawNoticeTimer = window.setTimeout(() => {
    drawNotice.value = null
    drawNoticeTimer = null
  }, 4000)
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
  hoverTooltip.value = null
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

function finishPolygon(): void {
  if (draftPolygon.value.length < 3) return
  const ring = draftPolygon.value.map(([lng, lat]) => [Number(lng.toFixed(8)), Number(lat.toFixed(8))])
  if (!polygonHasArea(ring)) {
    showDrawNotice('多边形无效：至少需要 3 个不重合且不共线的点。')
    return
  }
  const first = ring[0]!
  const closed = [...ring, first]
  const geometry: GeoJSONGeometry = { type: 'Polygon', coordinates: [closed] }
  draftPolygon.value = []
  rectStart.value = null
  rectEnd.value = null
  mapStore.setDrawMode('browse')
  void submitGeometry(geometry)
}

async function submitGeometry(geometry: GeoJSONGeometry): Promise<void> {
  await regionStore.resolveDrawing(geometry, 'WGS84')
}

function onSvgPointerDown(event: PointerEvent): void {
  if (event.button !== 0) return
  const p = localPoint(event)
  cursorLngLat.value = screenToLngLat(p.x, p.y)
  hoverTooltip.value = null
  if (mapStore.drawMode === 'browse') {
    // 点选候选点/药店时不启动地图拖拽，否则 setPointerCapture 会把 click 改派给 SVG，
    // 导致地图 marker 无法联动右侧详情（列表点击仍正常）。
    const target = event.target as Element | null
    if (target?.closest?.('.pt-candidate, .pt-facility')) return
    panning.value = true
    panStart = p
    panCenter = { x: center.x, y: center.y }
    svgRef.value?.setPointerCapture(event.pointerId)
  } else if (mapStore.drawMode === 'rectangle') {
    const ll = screenToLngLat(p.x, p.y)
    rectStart.value = ll
    rectEnd.value = ll
    draggingRect.value = true
    svgRef.value?.setPointerCapture(event.pointerId)
  } else if (mapStore.drawMode === 'polygon') {
    if (draftPolygon.value.length >= 3) {
      const first = lngLatToScreen(draftPolygon.value[0]![0], draftPolygon.value[0]![1])
      if (Math.hypot(first.x - p.x, first.y - p.y) < 11) {
        finishPolygon()
        return
      }
    }
    draftPolygon.value = [...draftPolygon.value, screenToLngLat(p.x, p.y)]
  }
}

function onSvgPointerMove(event: PointerEvent): void {
  const p = localPoint(event)
  cursorLngLat.value = screenToLngLat(p.x, p.y)
  if (panning.value && panStart && panCenter) {
    center.x = panCenter.x - (p.x - panStart.x) / scale.value
    center.y = panCenter.y - (p.y - panStart.y) / scale.value
    userHasMoved.value = true
  } else if (draggingRect.value) {
    rectEnd.value = screenToLngLat(p.x, p.y)
  }
}

function onSvgPointerUp(event: PointerEvent): void {
  if (svgRef.value?.hasPointerCapture(event.pointerId)) svgRef.value.releasePointerCapture(event.pointerId)
  if (panning.value) {
    panning.value = false
    panStart = null
    panCenter = null
    return
  }
  if (draggingRect.value) {
    draggingRect.value = false
    const p = localPoint(event)
    rectEnd.value = screenToLngLat(p.x, p.y)
    const start = rectStart.value
    const end = rectEnd.value
    if (!start || !end) return
    const a = lngLatToScreen(start[0], start[1])
    const b = lngLatToScreen(end[0], end[1])
    if (Math.abs(b.x - a.x) < 6 || Math.abs(b.y - a.y) < 6) {
      rectStart.value = null
      rectEnd.value = null
      showDrawNotice('矩形太小：请按住左键拖拽出更大的矩形。')
      return
    }
    const minLng = Math.min(start[0], end[0])
    const maxLng = Math.max(start[0], end[0])
    const minLat = Math.min(start[1], end[1])
    const maxLat = Math.max(start[1], end[1])
    const round = (v: number) => Number(v.toFixed(8))
    const ring = [
      [round(minLng), round(minLat)],
      [round(maxLng), round(minLat)],
      [round(maxLng), round(maxLat)],
      [round(minLng), round(maxLat)],
      [round(minLng), round(minLat)],
    ]
    if (!polygonHasArea(ring)) {
      rectStart.value = null
      rectEnd.value = null
      showDrawNotice('矩形太小或未拖拽：请按住左键拖拽出有效矩形。')
      return
    }
    drawNotice.value = null
    rectStart.value = null
    rectEnd.value = null
    mapStore.setDrawMode('browse')
    void submitGeometry({ type: 'Polygon', coordinates: [ring] })
  }
}

function onSvgPointerCancel(): void {
  panning.value = false
  draggingRect.value = false
  panStart = null
  panCenter = null
  rectStart.value = null
  rectEnd.value = null
}

function onSvgPointerLeave(): void {
  if (!panning.value && !draggingRect.value) {
    cursorLngLat.value = null
    hoverTooltip.value = null
  }
}

function zoomAt(factor: number, anchor: ScreenPoint): void {
  const oldScale = scale.value
  const newScale = clampScale(oldScale * factor)
  if (newScale === oldScale) return
  const wx = center.x + (anchor.x - width.value / 2) / oldScale
  const wy = center.y + (anchor.y - height.value / 2) / oldScale
  scale.value = newScale
  center.x = wx - (anchor.x - width.value / 2) / newScale
  center.y = wy - (anchor.y - height.value / 2) / newScale
  userHasMoved.value = true
}

function onWheel(event: WheelEvent): void {
  const factor = Math.exp(-event.deltaY * 0.0012)
  zoomAt(factor, localPoint(event))
}

function zoomBy(factor: number): void {
  zoomAt(factor, { x: width.value / 2, y: height.value / 2 })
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
  if (mapStore.drawMode === 'browse') return
  if (event.key === 'Escape') {
    event.preventDefault()
    cancelDrawing()
  } else if (event.key === 'Enter' && mapStore.drawMode === 'polygon') {
    event.preventDefault()
    finishPolygon()
  } else if (event.key === 'Backspace' && mapStore.drawMode === 'polygon') {
    event.preventDefault()
    draftPolygon.value = draftPolygon.value.slice(0, -1)
  }
}

function undoLastVertex(): void {
  draftPolygon.value = draftPolygon.value.slice(0, -1)
}

function pickMode(mode: 'browse' | 'rectangle' | 'polygon'): void {
  draftPolygon.value = []
  rectStart.value = null
  rectEnd.value = null
  mapStore.setDrawMode(mode)
  hoverTooltip.value = null
}

// ------------------------------------------------------------------ tooltips
function onPointHover(point: RenderPoint, event: PointerEvent): void {
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect) return
  const localX = event.clientX - rect.left
  const localY = event.clientY - rect.top
  const props = point.props
  let title = ''
  const lines: string[] = []
  if (point.layerId === 'facilities') {
    title = props.name || '药店 POI'
    if (props.address) lines.push(String(props.address))
    if (props.typecode) lines.push(`typecode ${props.typecode}`)
  } else if (point.layerId === 'candidates') {
    title = `${props.candidateId} · 单点评分第 ${props.rank} 名`
    lines.push(`评分 ${Number(props.score).toFixed(4)}`)
    lines.push(props.selectedByOptimization ? `★ MCLP 组合优化选中（标记 #${props.optimizationRank}，非优先级）` : '未入选 MCLP 组合优化推荐集')
    lines.push(`若单独新增可覆盖代理需求权重 ${Number(props.estimatedNewDemandWeight ?? 0).toFixed(2)}`)
    lines.push('点击查看候选点详情')
  } else {
    title = point.layerId
  }
  hoverTooltip.value = {
    x: Math.min(width.value - 238, Math.max(8, localX + 14)),
    y: Math.min(height.value - 126, Math.max(8, localY + 14)),
    title,
    lines,
  }
}

function onLineHover(line: RenderLine, event: PointerEvent): void {
  if (line.layerId !== 'walking_slopes') return
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect) return
  const localX = event.clientX - rect.left
  const localY = event.clientY - rect.top
  const tooltip = slopeTooltip(line.props)
  hoverTooltip.value = {
    x: Math.min(width.value - 238, Math.max(8, localX + 14)),
    y: Math.min(height.value - 126, Math.max(8, localY + 14)),
    title: tooltip.title,
    lines: tooltip.lines,
  }
}

function onPointClick(point: RenderPoint): void {
  if (point.layerId === 'candidates' && point.props.candidateId) {
    mapStore.selectCandidate(String(point.props.candidateId))
  }
}

function clearHover(): void {
  hoverTooltip.value = null
}

// -------------------------------------------------------------- misc display
const cursorText = computed(() => {
  if (!cursorLngLat.value) return '移动光标查看经纬度（WGS84）'
  const [lng, lat] = cursorLngLat.value
  return `光标 WGS84：${Math.abs(lng).toFixed(5)}°${lng >= 0 ? 'E' : 'W'}，${Math.abs(lat).toFixed(5)}°${lat >= 0 ? 'N' : 'S'}`
})

const scaleBar = computed(() => {
  const lat = worldToLngLat(center.x, center.y)[1]
  const metersPerPixel = (40075016.686 * Math.cos((lat * Math.PI) / 180)) / scale.value
  if (!Number.isFinite(metersPerPixel) || metersPerPixel <= 0) return { label: '—', width: 60 }
  const raw = metersPerPixel * 90
  const power = 10 ** Math.floor(Math.log10(Math.max(1e-6, raw)))
  const multiplier = [1, 2, 5, 10].find((m) => m * power >= raw) ?? 10
  const meters = multiplier * power
  const label = meters >= 1000 ? `${(meters / 1000).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} km` : `${Math.round(meters)} m`
  return { label, width: Math.max(30, Math.min(150, meters / metersPerPixel)) }
})

const showMapLoading = computed(() => taskStore.loading || (taskStore.loadingResult && !taskStore.result && !regionStore.current))

function updateSize(): void {
  if (!rootRef.value) return
  width.value = Math.max(320, rootRef.value.clientWidth)
  height.value = Math.max(280, rootRef.value.clientHeight)
}

watch(
  () => mapStore.drawMode,
  () => {
    hoverTooltip.value = null
  },
)

watch(
  () => regionStore.current?.regionId,
  () => {
    userHasMoved.value = false
    defaultViewShown.value = false
    void nextTick(() => fitToContent())
  },
)

watch(
  () => taskStore.result?.taskId,
  () => {
    if (taskStore.result) {
      userHasMoved.value = false
      defaultViewShown.value = false
      void nextTick(() => fitToContent())
    }
  },
)

watch(
  () => mapStore.fitRequest,
  () => {
    fitToContent()
  },
)

watch(
  () => mapStore.selectedCandidateId,
  () => {
    hoverTooltip.value = null
  },
)

onMounted(() => {
  updateSize()
  void nextTick(() => fitToContent())
  locateInitialPosition()
  window.addEventListener('keydown', onWindowKeyDown)
  window.addEventListener('pointerdown', onGlobalPointerDown)
  if (typeof ResizeObserver !== 'undefined' && rootRef.value) {
    resizeObserver = new ResizeObserver(() => {
      updateSize()
      if (!userHasMoved.value) fitToContent()
    })
    resizeObserver.observe(rootRef.value)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onWindowKeyDown)
  window.removeEventListener('pointerdown', onGlobalPointerDown)
  if (drawNoticeTimer !== null) window.clearTimeout(drawNoticeTimer)
  resizeObserver?.disconnect()
  resizeObserver = null
})
</script>

<template>
<div ref="rootRef" class="map-root" :data-geolocated="userLocated ? 'true' : 'false'" :data-default-location="defaultViewShown ? 'beijing' : ''" :data-rendered-layers="renderLayers.map((item) => item.layer.layerId).join(',')" :class="[`draw-${mapStore.drawMode}`, { panning }]" @contextmenu.prevent="onMapContextMenu($event)">
    <svg
      ref="svgRef"
      class="map-svg"
      :viewBox="`0 0 ${width} ${height}`"
      preserveAspectRatio="none"
      role="application"
      aria-label="分析结果矢量地图（WGS84）。可拖拽平移、滚轮缩放，并支持矩形/多边形绘制。"
      @pointerdown="onSvgPointerDown"
      @pointermove="onSvgPointerMove"
      @pointerup="onSvgPointerUp"
      @pointercancel="onSvgPointerCancel"
      @pointerleave="onSvgPointerLeave"
      @wheel.prevent="onWheel"
    >
      <defs>
        <pattern id="uncoveredHatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="8" height="8" fill="rgba(249, 115, 22, 0.16)" />
          <line x1="0" y1="0" x2="0" y2="8" stroke="rgba(234, 88, 12, 0.55)" stroke-width="1.6" />
        </pattern>
      </defs>

      <g v-for="rendered in renderLayers" :key="rendered.layer.layerId" :class="`layer-group layer-group-${rendered.layer.layerId}`">
        <path
          v-for="poly in rendered.polygons"
          :key="poly.key"
          :d="poly.d"
          :class="[`poly-${rendered.layer.layerId}`]"
          fill-rule="evenodd"
        />
        <path
          v-for="line in rendered.lines"
          :key="line.key"
          :d="line.d"
          :class="[`line-${rendered.layer.layerId}`]"
          :style="line.layerId === 'walking_slopes' ? { stroke: slopeColor(String(line.props.slopeBucket || 'FLAT')), strokeWidth: '2.4', opacity: 0.95 } : undefined"
          fill="none"
          stroke-linecap="round"
          stroke-linejoin="round"
          @pointermove.stop="onLineHover(line, $event)"
          @pointerleave="clearHover"
        />
        <template v-for="point in rendered.points" :key="point.key">
          <template v-if="rendered.layer.layerId === 'candidates'">
            <circle
              v-if="point.selected"
              :cx="point.x"
              :cy="point.y"
              r="12.5"
              class="candidate-halo"
            />
            <circle
              :cx="point.x"
              :cy="point.y"
              :r="point.picked ? 7.2 : 4.4"
              :class="['pt-candidate', { picked: point.picked, selected: point.selected }]"
              @pointermove.stop="onPointHover(point, $event)"
              @pointerleave="clearHover"
              @click.stop="onPointClick(point)"
            />
            <text
              v-if="point.picked"
              :x="point.x"
              :y="point.y + 3.2"
              text-anchor="middle"
              class="candidate-rank"
            >{{ point.props.optimizationRank ?? '' }}</text>
          </template>
          <circle
            v-else-if="rendered.layer.layerId === 'facilities'"
            :cx="point.x"
            :cy="point.y"
            r="4.4"
            class="pt-facility"
            @pointermove.stop="onPointHover(point, $event)"
            @pointerleave="clearHover"
          />
          <circle v-else :cx="point.x" :cy="point.y" r="3" class="pt-generic" />
        </template>
      </g>

      <!-- 绘制中的临时图形 -->
      <g v-if="mapStore.drawMode === 'polygon' && draftPolygonScreen.length">
        <polygon v-if="draftPolygonScreen.length >= 3" :points="draftPolygonPoints" class="draft-fill" />
        <polyline :points="draftPreviewPoints || draftPolygonPoints" class="draft-line" />
        <circle
          v-for="(point, index) in draftPolygonScreen"
          :key="index"
          :cx="point.x"
          :cy="point.y"
          :r="index === 0 ? 5.2 : 3.8"
          :class="['draft-vertex', { first: index === 0 }]"
        />
      </g>
      <g v-if="mapStore.drawMode === 'rectangle' && rectScreen">
        <polygon :points="rectScreen.points" class="draft-fill" />
        <rect :x="rectScreen.x" :y="rectScreen.y" :width="rectScreen.w" :height="rectScreen.h" class="draft-rect" />
      </g>
      <!-- 当前位置蓝色圆点光标 -->
      <g v-if="userLocationScreen" class="user-location" :transform="`translate(${userLocationScreen.x} ${userLocationScreen.y})`" pointer-events="none">
        <circle v-if="userAccuracyScreenRadius > 0" :r="userAccuracyScreenRadius" fill="rgba(59,130,246,0.12)" stroke="rgba(37,99,235,0.55)" stroke-width="1" stroke-dasharray="4 3" />
        <circle r="14" fill="rgba(37,99,235,0.18)" />
        <circle r="7" fill="#2563eb" stroke="#ffffff" stroke-width="2.5" />
        <text x="14" y="4" font-size="11" font-weight="600" fill="#1d4ed8" stroke="#ffffff" stroke-width="3" paint-order="stroke">{{ userAccuracyLabel }}</text>
      </g>
      <!-- Agent MAP_FLY_TO 地点标记（与“我的位置”蓝色设备定位标记区分） -->
      <g v-if="focusLocationScreen && mapStore.focusLocation" class="focus-location-marker" :transform="`translate(${focusLocationScreen.x} ${focusLocationScreen.y})`" pointer-events="none">
        <circle r="11" fill="rgba(30,90,84,0.16)" />
        <circle r="5.5" fill="#1e5a54" stroke="#ffffff" stroke-width="2" />
        <text x="14" y="4" font-size="11" font-weight="600" fill="#173f3a" stroke="#ffffff" stroke-width="3" paint-order="stroke">{{ mapStore.focusLocation.locationName }}</text>
      </g>
    </svg>

    <!-- 背景网格 -->
    <div class="map-grid" aria-hidden="true"></div>

    <!-- 左上工具栏 -->
    <div class="map-toolbar card">
      <div class="tool-group">
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'browse' }" type="button" title="浏览：拖拽平移 / 滚轮缩放 / 点击候选点；右键取消已选区域" @click="pickMode('browse')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M6 3v7l2.2-2 2 4.5 2-.9-2-4.4h3L6 3Z" stroke-linejoin="round" /></svg>
          浏览
        </button>
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'rectangle' }" type="button" title="绘制矩形区域；右键取消绘制" @click="pickMode('rectangle')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3.5" y="5" width="13" height="10" rx="1" /></svg>
          矩形
        </button>
        <button class="tool-btn" :class="{ active: mapStore.drawMode === 'polygon' }" type="button" title="逐点绘制多边形区域；右键取消绘制" @click="pickMode('polygon')">
          <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 14 6 5l8-1 3 7-6 5-7-2Z" /></svg>
          多边形
        </button>
      </div>
      <template v-if="mapStore.drawMode === 'polygon'">
        <span class="tool-divider"></span>
        <button class="btn btn-primary btn-sm" type="button" :disabled="draftPolygon.length < 3" @click="finishPolygon">
          完成绘制（{{ draftPolygon.length }} 点）
        </button>
        <button class="btn btn-sm btn-ghost" type="button" :disabled="!draftPolygon.length" @click="undoLastVertex">撤销上一点</button>
        <span class="tool-hint">右键取消绘制</span>
      </template>
      <template v-else-if="mapStore.drawMode === 'rectangle'">
        <span class="tool-divider"></span>
        <span class="tool-hint">在地图上按住左键拖拽，释放即提交矩形；右键取消绘制</span>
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
      <div class="legend-note">内置 WGS84 矢量画布 · 无在线底图</div>
    </div>

    <!-- 右下缩放控件 -->
    <div class="zoom-controls card">
      <button type="button" title="放大" @click="zoomBy(1.45)">+</button>
      <button type="button" title="缩小" @click="zoomBy(1 / 1.45)">−</button>
      <button type="button" title="适应当前区域范围" class="zoom-fit" @click="fitToContent">
        <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M3 7V3h4M13 3h4v4M17 13v4h-4M7 17H3v-4" /></svg>
      </button>
    </div>

    <!-- 底部状态栏 -->
    <div class="map-status">
      <span class="status-coord mono">{{ cursorText }}</span>
      <span class="status-right">
        <span class="scale-bar-wrap" :title="`比例尺：${scaleBar.label}`">
          <i class="scale-bar" :style="{ width: `${scaleBar.width}px` }"></i>
          <span class="mono">{{ scaleBar.label }}</span>
        </span>
        <span class="status-attribution">坐标：GeoJSON [经度, 纬度] · WGS84（EPSG:4326）</span>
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
    <div v-else-if="showMapLoading" class="map-loading">
      <span class="spinner"></span>
      <span>{{ taskStore.loading ? '正在查询任务…' : '正在加载任务结果与图层…' }}</span>
    </div>
    <div v-if="defaultViewShown" class="map-default-hint" data-testid="map-default-location" role="status">
      未获得定位权限，默认地图位置：北京
    </div>
    <div v-if="taskStore.result && !mapStore.isVisible('coverage') && !mapStore.isVisible('facilities') && !mapStore.isVisible('candidates')" class="map-hidden-hint">
      核心结果图层均已隐藏，可在右上角「图层控制」中重新勾选。
    </div>
  </div>
</template>

<style scoped>
.map-root {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 300px;
  overflow: hidden;
  background: #f8fafc;
  isolation: isolate;
  touch-action: none;
}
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
.map-grid {
  position: absolute;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  background-color: #f4f7fb;
  background-image:
    linear-gradient(rgba(148, 163, 184, 0.13) 1px, transparent 1px),
    linear-gradient(90deg, rgba(148, 163, 184, 0.13) 1px, transparent 1px),
    radial-gradient(circle at 50% 42%, rgba(219, 234, 254, 0.6), transparent 62%);
  background-size:
    28px 28px,
    28px 28px,
    100% 100%;
}
.map-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  display: block;
  cursor: grab;
  user-select: none;
  outline: none;
}
.draw-rectangle .map-svg,
.draw-polygon .map-svg {
  cursor: crosshair;
}
.panning .map-svg {
  cursor: grabbing;
}

/* 图层样式 */
.poly-region {
  fill: rgba(15, 23, 42, 0.015);
  stroke: #0f172a;
  stroke-width: 2;
  stroke-linejoin: round;
  vector-effect: non-scaling-stroke;
  pointer-events: none;
}
.poly-coverage {
  fill: rgba(37, 99, 235, 0.23);
  stroke: rgba(37, 99, 235, 0.55);
  stroke-width: 1;
  pointer-events: none;
}
.poly-uncovered_areas {
  fill: url(#uncoveredHatch);
  stroke: #ea580c;
  stroke-width: 1.3;
  stroke-dasharray: 5 3;
  pointer-events: none;
}
.poly-candidate_service_areas {
  fill: rgba(16, 185, 129, 0.08);
  stroke: rgba(5, 150, 105, 0.62);
  stroke-width: 1.2;
  stroke-dasharray: 4 3;
  pointer-events: none;
}
.poly-waterways {
  fill: rgba(125, 211, 252, 0.5);
  stroke: #38bdf8;
  stroke-width: 1;
  pointer-events: none;
}
.poly-facilities,
.poly-candidates,
.poly-roads,
.poly-bridges {
  display: none;
}
.line-roads {
  stroke: #94a3b8;
  stroke-width: 1.1;
  opacity: 0.85;
  pointer-events: none;
}
.line-waterways {
  stroke: #38bdf8;
  stroke-width: 1.6;
  opacity: 0.9;
  pointer-events: none;
}
.line-walking_slopes {
  pointer-events: stroke;
  cursor: help;
}
.line-bridges {
  stroke: #7c3aed;
  stroke-width: 2.2;
  opacity: 0.9;
  pointer-events: none;
}
.pt-facility {
  fill: #dc2626;
  stroke: #ffffff;
  stroke-width: 1.6;
  cursor: help;
  filter: drop-shadow(0 1px 1.5px rgba(127, 29, 29, 0.35));
}
.pt-candidate {
  fill: #f59e0b;
  stroke: #ffffff;
  stroke-width: 1.5;
  cursor: pointer;
  filter: drop-shadow(0 1px 2px rgba(120, 53, 15, 0.4));
  transition: r 0.12s ease;
}
.pt-candidate:hover {
  r: 6px;
  fill: #fbbf24;
}
.pt-candidate.picked {
  fill: #059669;
  stroke-width: 2.2;
  filter: drop-shadow(0 2px 4px rgba(6, 95, 70, 0.55));
}
.pt-candidate.picked:hover {
  fill: #10b981;
}
.pt-candidate.selected {
  stroke: #1d4ed8;
  stroke-width: 2.6;
}
.candidate-halo {
  fill: rgba(37, 99, 235, 0.12);
  stroke: #2563eb;
  stroke-width: 1.5;
  stroke-dasharray: 3 2.5;
  pointer-events: none;
}
.candidate-rank {
  fill: #ffffff;
  font-size: 8.5px;
  font-weight: 800;
  pointer-events: none;
  font-family: var(--font-mono);
}
.pt-generic {
  fill: #64748b;
  pointer-events: none;
}

/* 绘制草稿 */
.draft-fill {
  fill: rgba(37, 99, 235, 0.14);
  stroke: none;
  pointer-events: none;
}
.draft-line {
  fill: none;
  stroke: #2563eb;
  stroke-width: 1.8;
  stroke-dasharray: 5 3;
  stroke-linejoin: round;
  stroke-linecap: round;
  pointer-events: none;
}
.draft-rect {
  fill: rgba(37, 99, 235, 0.1);
  stroke: #2563eb;
  stroke-width: 1.8;
  stroke-dasharray: 6 4;
  pointer-events: none;
}
.draft-vertex {
  fill: #ffffff;
  stroke: #2563eb;
  stroke-width: 2;
  pointer-events: none;
}
.draft-vertex.first {
  fill: #2563eb;
}

/* 工具栏 */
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

/* 底栏 */
.map-status {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 28px;
  z-index: 7;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 10px;
  background: rgba(255, 255, 255, 0.94);
  border-top: 1px solid var(--border);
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
  gap: 12px;
  flex: none;
}
.scale-bar-wrap {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.scale-bar {
  display: inline-block;
  height: 5px;
  border: 1.2px solid #64748b;
  border-top: none;
  min-width: 30px;
}
.status-attribution {
  color: #94a3b8;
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
  max-width: 410px;
  padding: 24px 26px;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
  box-shadow: var(--shadow);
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
  .layer-control {
    top: 64px !important;
  }
}
</style>
