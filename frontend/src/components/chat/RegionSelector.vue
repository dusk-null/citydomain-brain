<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { useMapStore } from '@/stores/map'
import { useRegionStore } from '@/stores/region'
import { formatAreaSquareMeters, formatCoordinate, regionTypeText } from '@/utils/format'

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })
const emit = defineEmits<{ (e: 'focus-map'): void }>()

const regionStore = useRegionStore()
const mapStore = useMapStore()

type Tab = 'administrative' | 'address' | 'drawing'
const activeTab = ref<Tab>('administrative')
const expanded = ref(true)

const adminName = ref('南山区')
const adminCity = ref('深圳市')
const adminLevel = ref<'DISTRICT' | 'CITY' | 'PROVINCE'>('DISTRICT')

const address = ref('深圳大学')
const addressCity = ref('深圳市')
const radiusMeters = ref<number | null>(3000)

const current = computed(() => regionStore.current)
const busy = computed(() => regionStore.loading)
const error = computed(() => regionStore.error)

watch(
  () => regionStore.current?.regionId,
  (id) => {
    if (id && !props.embedded) expanded.value = false
  },
)

const tabs: Array<{ key: Tab; label: string }> = [
  { key: 'administrative', label: '行政区' },
  { key: 'address', label: '地址+半径' },
  { key: 'drawing', label: '地图绘制' },
]

async function submitAdministrative() {
  if (!adminName.value.trim()) return
  await regionStore.resolveAdministrative({
    name: adminName.value.trim(),
    city: adminCity.value.trim() || undefined,
    level: adminLevel.value,
  })
}

async function submitAddress() {
  if (!address.value.trim()) return
  const radius = Number(radiusMeters.value)
  if (!Number.isFinite(radius) || radius <= 0 || radius > 50000) {
    regionStore.error = '半径必须是 (0, 50000] 范围内的米数'
    return
  }
  await regionStore.resolveAddressBuffer({ address: address.value.trim(), city: addressCity.value.trim() || undefined, radiusMeters: radius })
}

function startDrawing(mode: 'rectangle' | 'polygon') {
  mapStore.setDrawMode(mode)
  emit('focus-map')
}
</script>

<template>
  <section class="card region-selector" :class="{ embedded: props.embedded }">
    <header v-if="!props.embedded" class="region-header">
      <div class="section-title"><span class="step">1</span> 分析区域</div>
      <button class="link-btn small" type="button" @click="expanded = !expanded">
        {{ expanded ? '收起' : current ? '更换区域' : '展开' }}
      </button>
    </header>
    <div v-if="props.embedded" class="embedded-label">区域来源（行政区 / 地址+半径 / 地图绘制）</div>

    <div v-if="!props.embedded && !expanded && current" class="region-summary">
      <div class="region-name-row">
        <span class="region-name">{{ current.name || current.formattedAddress || '当前分析区域' }}</span>
        <span class="badge badge-blue">{{ regionTypeText(current.regionType) }}</span>
      </div>
      <div class="region-meta">
        <span>{{ formatAreaSquareMeters(current.areaSquareMeters) }}</span>
        <span>{{ current.geometryType }}</span>
        <span>{{ current.sourceProvider }} → {{ current.coordinateSystem }}</span>
      </div>
      <div class="region-coord mono">{{ formatCoordinate(current.centroid?.[0], current.centroid?.[1]) }} · {{ current.metricCrs }}</div>
    </div>

    <template v-else>
      <div class="tabs region-tabs">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          class="tab"
          :class="{ active: activeTab === tab.key }"
          @click="activeTab = tab.key"
        >
          {{ tab.label }}
        </button>
      </div>

      <div v-if="activeTab === 'administrative'" class="region-body">
        <div class="field-row">
          <label class="field">
            <span class="field-label">行政区名称</span>
            <input v-model="adminName" class="input" placeholder="例如：南山区" @keyup.enter="submitAdministrative" />
          </label>
          <label class="field level-field">
            <span class="field-label">级别</span>
            <select v-model="adminLevel" class="select">
              <option value="DISTRICT">区/县</option>
              <option value="CITY">地级市</option>
              <option value="PROVINCE">省</option>
            </select>
          </label>
        </div>
        <label class="field">
          <span class="field-label">上级城市 <span class="muted">（消除重名，建议填写）</span></span>
          <input v-model="adminCity" class="input" placeholder="例如：深圳市" @keyup.enter="submitAdministrative" />
        </label>
        <button class="btn btn-primary btn-block" :disabled="busy || !adminName.trim()" type="button" @click="submitAdministrative">
          <span v-if="busy" class="spinner spinner-light"></span>
          {{ busy ? '正在解析行政区边界…' : '解析行政区边界' }}
        </button>
        <p class="field-hint">边界来源高德地图（GCJ-02），后端会执行专用偏移纠正后统一为内部 WGS84。同名行政区请填写上级城市。</p>
      </div>

      <div v-else-if="activeTab === 'address'" class="region-body">
        <label class="field">
          <span class="field-label">中心地址</span>
          <input v-model="address" class="input" placeholder="例如：深圳大学" @keyup.enter="submitAddress" />
        </label>
        <div class="field-row">
          <label class="field">
            <span class="field-label">城市</span>
            <input v-model="addressCity" class="input" placeholder="例如：深圳市" @keyup.enter="submitAddress" />
          </label>
          <label class="field radius-field">
            <span class="field-label">半径（米）</span>
            <input v-model.number="radiusMeters" type="number" min="1" max="50000" class="input" @keyup.enter="submitAddress" />
          </label>
        </div>
        <button class="btn btn-primary btn-block" :disabled="busy || !address.trim()" type="button" @click="submitAddress">
          <span v-if="busy" class="spinner spinner-light"></span>
          {{ busy ? '正在地理编码并构造缓冲区…' : '解析地址缓冲区' }}
        </button>
        <p class="field-hint">后端先地理编码（GCJ-02 → WGS84），再在适用 UTM 米制投影中执行半径缓冲，输出闭合 Polygon；缓冲区是欧氏圆，不代表道路可达范围。</p>
      </div>

      <div v-else class="region-body">
        <div class="draw-buttons">
          <button class="btn draw-btn" :class="{ active: mapStore.drawMode === 'rectangle' }" type="button" @click="startDrawing('rectangle')">
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="5" width="14" height="10" rx="1" /></svg>
            矩形绘制
          </button>
          <button class="btn draw-btn" :class="{ active: mapStore.drawMode === 'polygon' }" type="button" @click="startDrawing('polygon')">
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 14 6 5l8-1 3 7-6 5-7-2Z" /></svg>
            多边形绘制
          </button>
        </div>
        <button v-if="mapStore.drawMode !== 'browse'" class="btn btn-sm btn-block" type="button" @click="mapStore.setDrawMode('browse')">取消绘制</button>
        <p class="field-hint">
          在中间地图上绘制：<b>矩形</b>按住拖拽释放；<b>多边形</b>逐点单击、双击结束（至少 3 个点）；Esc / 取消绘制可中止。
          高德底图下 MouseTool 输出 GCJ-02，前端以 <span class="mono">coordinateSystem: "GCJ02"</span> 提交后端专用纠偏；
          内置矢量地图下以 <span class="mono">coordinateSystem: "WGS84"</span> 提交；矩形由后端标准化为闭合 Polygon。绘制完成后区域会自动同步到对话并等待确认。
        </p>
      </div>

      <div v-if="error" class="error-box" role="alert">{{ error }}</div>

      <div v-if="current" class="region-current">
        <div class="region-name-row">
          <span class="region-name">{{ current.name || current.formattedAddress || '当前分析区域' }}</span>
          <span class="badge badge-blue">{{ regionTypeText(current.regionType) }}</span>
        </div>
        <div class="region-meta">
          <span>{{ formatAreaSquareMeters(current.areaSquareMeters) }}</span>
          <span>{{ current.geometryType }}</span>
          <span>源坐标 {{ current.sourceCoordinateSystem }}</span>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.region-selector {
  padding: 12px;
  flex: none;
}
.region-selector.embedded {
  padding: 0;
  border: none;
  box-shadow: none;
  background: transparent;
  border-radius: 0;
}
.embedded-label {
  font-size: 10.5px;
  font-weight: 700;
  color: #64748b;
  margin-bottom: 6px;
}
.region-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.region-tabs {
  margin: 0 -12px 10px;
  padding: 0 8px;
}
.region-tabs .tab {
  flex: 1;
  padding-left: 4px;
  padding-right: 4px;
}
.region-body {
  display: flex;
  flex-direction: column;
  gap: 9px;
}
.level-field {
  width: 96px;
  flex: none !important;
}
.radius-field {
  width: 120px;
  flex: none !important;
}
.region-summary {
  cursor: pointer;
}
.region-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.region-name {
  font-weight: 700;
  font-size: 13px;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.region-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin-top: 5px;
  color: var(--muted);
  font-size: 11.5px;
}
.region-coord {
  margin-top: 3px;
  color: var(--muted);
}
.region-current {
  border-top: 1px dashed var(--border);
  margin-top: 2px;
  padding-top: 9px;
}
.draw-buttons {
  display: flex;
  gap: 8px;
}
.draw-btn {
  flex: 1;
  gap: 7px;
}
.draw-btn.active {
  background: var(--primary-soft);
  border-color: var(--primary);
  color: var(--primary-600);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.1);
}
</style>
