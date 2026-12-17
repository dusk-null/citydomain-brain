<script setup lang="ts">
import { computed } from 'vue'

import { useTaskStore } from '@/stores/task'
import { dataModeText, formatNumber, formatTime } from '@/utils/format'

const taskStore = useTaskStore()
const result = computed(() => taskStore.result)
const quality = computed(() => result.value?.dataQuality)

const DATASET_LABEL: Record<string, string> = {
  ROAD: '道路',
  WATERWAY: '水系',
  BRIDGE_TUNNEL: '桥梁 / 隧道标签',
  PHARMACY_POI: '药店 POI',
  POI: 'POI',
  DEMAND_ANCHOR_POI: '需求锚点 POI（住宅小区等）',
}
const CHECK_LABEL: Record<string, string> = {
  coordinateNormalization: '坐标纠正与统一',
  geometryValidity: '几何有效性',
  regionClipping: '区域裁剪',
  dataCompleteness: '数据完整性',
  dataModeDisclosure: '数据模式披露',
  networkDiagnostics: '路网连通性诊断',
  networkCoverage: '网络距离覆盖',
  populationData: '人口数据',
  landUseData: '土地用途/规划数据',
  temporalFreshness: '数据时效性',
}
const CHECK_BADGE: Record<string, string> = {
  PASSED: 'badge-green',
  GOOD: 'badge-green',
  REAL: 'badge-green',
  REPAIRED: 'badge-amber',
  DEGRADED: 'badge-amber',
  MOCK: 'badge-orange',
  NOT_ENABLED: 'badge-gray',
  NOT_AVAILABLE: 'badge-amber',
  UNKNOWN: 'badge-gray',
}

function datasetLabel(type: string): string {
  return DATASET_LABEL[type] ?? type
}

function checkBadge(status: string): string {
  return CHECK_BADGE[status] ?? 'badge-blue'
}

function checkLabel(name: string): string {
  return CHECK_LABEL[name] ?? name
}
</script>

<template>
  <div v-if="result && quality" class="quality">
    <!-- 总体状态 -->
    <section class="dq-card card">
      <header class="dq-head">
        <div class="section-title"><span class="step">✓</span> 数据质量与模式披露</div>
        <span class="badge" :class="quality.overallStatus === 'GOOD' ? 'badge-green' : quality.overallStatus === 'DEGRADED' ? 'badge-amber' : 'badge-red'">
          总体 {{ quality.overallStatus }}
        </span>
      </header>
      <p class="dq-disclosure">{{ quality.dataModeDisclosure }}</p>
      <div class="dq-mode-row">
        <span class="dq-chip">请求模式 <b>{{ dataModeText(quality.requestedDataMode) }}</b></span>
        <span class="dq-chip">生效模式 <b>{{ dataModeText(quality.effectiveDataMode) }}</b></span>
        <span class="dq-chip">算法版本 <b>见下方清单</b></span>
      </div>
      <div v-if="quality.fallback?.fallbackApplied" class="warn-box">
        <b>AUTO 降级记录：</b>请求 AUTO → 生效 MOCK；原因：{{ quality.fallback.reason }}
        <div v-if="quality.fallback.occurredAt" class="small">发生时间：{{ quality.fallback.occurredAt }}</div>
      </div>
      <div v-if="quality.warnings.length" class="warn-list">
        <div class="warn-title">数据质量警告（{{ quality.warnings.length }}）</div>
        <ul>
          <li v-for="(warning, idx) in quality.warnings" :key="idx">{{ warning }}</li>
        </ul>
      </div>
    </section>

    <!-- 数据集 -->
    <section class="dq-card card">
      <div class="section-title"><span class="step">DB</span> 数据源、坐标转换与许可</div>
      <div class="dataset-list">
        <article v-for="ds in result.datasets" :key="ds.datasetId" class="dataset-item">
          <header class="ds-head">
            <span class="ds-name">{{ datasetLabel(ds.datasetType) }}</span>
            <span class="badge badge-gray">{{ ds.provider }}</span>
            <span class="badge" :class="ds.qualityStatus === 'GOOD' ? 'badge-green' : ds.qualityStatus === 'DEGRADED' ? 'badge-amber' : 'badge-red'">{{ ds.qualityStatus }}</span>
            <span class="badge badge-blue">{{ ds.dataMode }}</span>
            <span class="ds-count">{{ ds.featureCount }} 个要素</span>
          </header>
          <div class="ds-meta-grid">
            <span>源坐标：<b>{{ ds.sourceCoordinateSystem }}</b>（{{ ds.sourceCrs }}）</span>
            <span>内部坐标：<b>{{ ds.internalCrs }}</b>（WGS84）</span>
            <span>获取时间：<b>{{ formatTime(ds.fetchedAt) }}</b></span>
            <span>裁剪：<b>{{ ds.clipApplied ? '已按分析区域裁剪' : '未裁剪' }}</b></span>
          </div>
          <div class="ds-transforms">
            <span class="ds-label">转换链：</span>
            <span v-for="(tr, idx) in ds.transformationApplied" :key="idx" class="transform-chip">{{ tr }}</span>
            <span v-if="!ds.transformationApplied.length" class="muted">无（源即内部坐标）</span>
          </div>
          <div v-if="ds.warnings.length" class="ds-warnings">
            <span class="ds-label">警告：</span>
            <span v-for="(w, idx) in ds.warnings" :key="idx" class="ds-warn-item">{{ w }}</span>
          </div>
          <div v-if="ds.licenseMetadata" class="ds-license">
            <span class="ds-label">许可与署名：</span>
            {{ ds.licenseMetadata.name || '未声明许可' }} · {{ ds.licenseMetadata.attribution || '—' }}
            <span v-if="ds.licenseMetadata.note" class="muted"> · {{ ds.licenseMetadata.note }}</span>
          </div>
        </article>
      </div>
    </section>

    <!-- 质量检查项 -->
    <section class="dq-card card">
      <div class="section-title"><span class="step">✓</span> 质量检查项</div>
      <div class="checks">
        <div v-for="check in quality.checks" :key="check.name" class="check-row">
          <div class="check-name">{{ checkLabel(check.name) }}</div>
          <span class="badge" :class="checkBadge(String(check.status))">{{ check.status }}</span>
          <div class="check-note">
            {{ check.note || '' }}
            <template v-if="check.repairs?.length"> · 修复记录：{{ check.repairs.join('；') }}</template>
          </div>
        </div>
      </div>
    </section>

    <!-- 环境摘要 -->
    <section class="dq-card card">
      <div class="section-title"><span class="step">ENV</span> 环境摘要与网络诊断口径</div>
      <p class="dq-disclosure">{{ result.environment.summary }}</p>
      <div class="env-grid">
        <div><span>道路长度</span><b>{{ formatNumber(result.environment.roadLengthKilometers, 2) }} km</b></div>
        <div><span>道路密度</span><b>{{ formatNumber(result.environment.roadDensityKmPerKm2, 2) }} km/km²</b></div>
        <div><span>水系要素</span><b>{{ result.environment.waterFeatureCount }} 个</b></div>
        <div><span>桥梁 / 隧道标签</span><b>{{ result.environment.bridgeCount }} / {{ result.environment.tunnelCount }} 个 way</b></div>
      </div>
      <p v-if="result.environment.networkSummary" class="dq-disclosure"><b>路网诊断：</b>{{ result.environment.networkSummary }}</p>
      <div class="info-box">
        <b>网络覆盖未启用：</b>{{ result.environment.networkCoverageNote }}
        <div class="small" style="margin-top: 3px">{{ result.environment.bridgeEvidenceNote }}</div>
      </div>
    </section>

    <!-- 算法 -->
    <section class="dq-card card">
      <div class="section-title"><span class="step">ƒ</span> 算法名称、版本与配置</div>
      <div class="algo-list">
        <div v-for="alg in result.algorithms" :key="`${alg.role}-${alg.name}`" class="algo-item">
          <div class="algo-head">
            <span class="algo-role">{{ alg.role }}</span>
            <span class="mono strong">{{ alg.name }}</span>
            <span class="badge badge-gray">v{{ alg.version }}</span>
          </div>
          <div class="algo-config mono">{{ JSON.stringify(alg.config) }}</div>
        </div>
      </div>
    </section>

    <!-- 限制 -->
    <section class="dq-card card">
      <div class="section-title"><span class="step">!</span> 限制、风险与禁止性表述</div>
      <ol class="limit-list">
        <li v-for="(lim, idx) in result.limitations" :key="idx">{{ lim }}</li>
      </ol>
    </section>

    <!-- 完整报告 -->
    <section class="dq-card card">
      <div class="dq-head">
        <div class="section-title"><span class="step">≡</span> {{ result.report.title }}</div>
        <span class="badge badge-gray">模板 v{{ result.report.templateVersion }}</span>
      </div>
      <div class="report-meta">
        解释生成：{{ result.explanation.llmUsed ? 'DeepSeek 语言润色（数字证据校验通过）' : '确定性模板（所有数字绑定结构化指标）' }} · 校验 {{ result.explanation.validation }}
      </div>
      <details v-for="(section, idx) in result.report.sections" :key="idx" class="report-section" :open="idx === 0">
        <summary>{{ section.heading }}</summary>
        <p v-for="(para, pidx) in section.paragraphs" :key="pidx">{{ para }}</p>
      </details>
    </section>
  </div>
  <div v-else class="empty-state"><span class="spinner"></span> 正在加载质量与口径信息…</div>
</template>

<style scoped>
.quality {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.dq-card {
  padding: 11px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.dq-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.dq-disclosure {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--text-2);
}
.dq-mode-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.dq-chip {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 3px 7px;
  font-size: 10.5px;
  color: var(--muted);
}
.dq-chip b {
  color: var(--text-2);
  font-weight: 600;
}
.warn-list {
  background: #fffdf5;
  border: 1px solid #fde68a;
  border-radius: 8px;
  padding: 7px 9px;
}
.warn-title {
  font-size: 11px;
  font-weight: 700;
  color: #92400e;
  margin-bottom: 3px;
}
.warn-list ul {
  margin: 0;
  padding-left: 16px;
  font-size: 10.5px;
  line-height: 1.6;
  color: #78350f;
}
.dataset-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.dataset-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
  background: #fcfdff;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ds-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.ds-name {
  font-weight: 700;
  font-size: 12px;
  color: var(--text);
}
.ds-count {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--muted);
  font-family: var(--font-mono);
  white-space: nowrap;
}
.ds-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 3px 10px;
  font-size: 10.5px;
  color: var(--muted);
}
.ds-meta-grid b {
  color: var(--text-2);
  font-weight: 600;
}
.ds-transforms,
.ds-warnings,
.ds-license {
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--muted);
  word-break: break-word;
}
.ds-label {
  font-weight: 600;
  color: var(--text-2);
}
.transform-chip {
  display: inline-block;
  background: #f1f5f9;
  color: #475569;
  border-radius: 4px;
  padding: 1px 5px;
  margin: 1px 3px 1px 0;
  font-size: 10px;
}
.ds-warn-item {
  display: block;
  padding-left: 8px;
  border-left: 2px solid #fcd34d;
  margin: 2px 0;
  color: #78350f;
}
.checks {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.check-row {
  display: grid;
  grid-template-columns: 112px 86px minmax(0, 1fr);
  align-items: start;
  gap: 6px;
  padding: 4px 0;
  border-bottom: 1px solid #f1f5f9;
  font-size: 11px;
}
.check-row:last-child {
  border-bottom: none;
}
.check-name {
  font-weight: 600;
  color: var(--text-2);
}
.check-row .badge {
  justify-self: start;
  height: 19px;
  font-size: 9.5px;
}
.check-note {
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.5;
  word-break: break-word;
}
.env-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 5px;
}
.env-grid > div {
  display: flex;
  flex-direction: column;
  gap: 1px;
  border: 1px solid var(--border);
  border-radius: 7px;
  padding: 5px 7px;
  background: #f8fafc;
}
.env-grid span {
  font-size: 10px;
  color: var(--muted);
}
.env-grid b {
  font-size: 11.5px;
  color: var(--text);
  font-weight: 700;
}
.algo-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.algo-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px 8px;
  background: #fcfdff;
}
.algo-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  margin-bottom: 3px;
}
.algo-role {
  font-size: 11px;
  font-weight: 700;
  color: var(--text-2);
}
.algo-config {
  font-size: 10px;
  color: #64748b;
  word-break: break-all;
  line-height: 1.5;
}
.limit-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 11px;
  line-height: 1.6;
  color: var(--text-2);
}
.report-meta {
  font-size: 10.5px;
  color: var(--muted);
  line-height: 1.5;
}
.report-section {
  border-top: 1px dashed var(--border);
  padding-top: 5px;
}
.report-section summary {
  cursor: pointer;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-2);
  padding: 2px 0;
}
.report-section p {
  margin: 4px 0 0;
  font-size: 11px;
  line-height: 1.65;
  color: #475569;
  word-break: break-word;
}
</style>
