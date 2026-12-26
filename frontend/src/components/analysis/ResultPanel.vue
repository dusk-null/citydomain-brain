<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'

import { useMapStore } from '@/stores/map'
import { useTaskStore } from '@/stores/task'
import { formatNumber, formatTime } from '@/utils/format'
import { downloadTaskReport, type ReportExportFormat } from '@/api/tasks'
import { apiErrorMessage } from '@/api/http'

import CandidateDetail from './CandidateDetail.vue'
import CandidateList from './CandidateList.vue'
import DataQualityNotice from './DataQualityNotice.vue'
import MetricSummary from './MetricSummary.vue'
import TaskPlanCard from './TaskPlanCard.vue'
import WhatIfTable from './WhatIfTable.vue'

// ECharts 及其图表组件仅在结果图表出现时加载，避免拖慢首屏
const AnalysisChart = defineAsyncComponent(() => import('./AnalysisChart.vue'))

type TabKey = 'summary' | 'candidates' | 'whatif' | 'quality'

const taskStore = useTaskStore()
const mapStore = useMapStore()
const activeTab = ref<TabKey>('summary')
const exporting = ref<ReportExportFormat | null>(null)
const exportError = ref<string | null>(null)

const task = computed(() => taskStore.task)
const result = computed(() => taskStore.result)

const tabs = computed(() => [
  { key: 'summary' as TabKey, label: '摘要', count: null as number | null },
  { key: 'candidates' as TabKey, label: '候选点', count: taskStore.candidates?.items.length ?? null },
  { key: 'whatif' as TabKey, label: '方案对比', count: result.value?.whatIf.length ?? null },
  { key: 'quality' as TabKey, label: '数据与口径', count: null },
])

const statusText = computed(() => {
  switch (task.value?.status) {
    case 'FAILED':
      return '任务失败'
    case 'CANCELLED':
      return '任务已取消'
    case 'WAITING_CLARIFICATION':
      return '等待澄清参数'
    default:
      return '分析进行中'
  }
})

const activeCount = computed(() => Number(result.value?.parameters?.newFacilityCount?.effectiveValue ?? 0))
const suggestedCount = computed(() =>
  Number(result.value?.suggestedFacilityCount ?? result.value?.parameters?.newFacilityCount?.effectiveValue ?? 0),
)
const walking = computed(() => result.value?.metrics.walkingAccessibility)
const walkingMode = computed(() => result.value?.optimization?.analysisMode === 'WALKING_NETWORK' && Boolean(walking.value?.available))
const slopeQuality = computed(() => (walking.value?.dataQuality ?? {}) as Record<string, any>)
const slopeSourceText = computed(() => {
  const counts = (walking.value?.slopeSourceCounts ?? slopeQuality.value.slopeSourceCounts ?? {}) as Record<string, number>
  const dem = Number(walking.value?.demSampledEdgeCount ?? counts.DEM_SAMPLED ?? 0)
  const tagged = Number(counts.TAGGED ?? slopeQuality.value.inclineTaggedEdgeCount ?? 0)
  const flat = Number(counts.FLAT ?? 0)
  return `DEM ${dem} 条 / incline 标签 ${tagged} 条 / 平地 ${flat} 条`
})
const demStatusText = computed(() => {
  const status = String(walking.value?.demStatus ?? slopeQuality.value.demStatus ?? 'NOT_AVAILABLE')
  const sampled = Number(slopeQuality.value.demSampledEdgeCount ?? walking.value?.demSampledEdgeCount ?? 0)
  const eligible = Number(slopeQuality.value.demEligibleEdgeCount ?? sampled)
  if (eligible <= 0) return status
  const pts = `${Number(slopeQuality.value.demReturnedPointCount ?? 0)}/${Number(slopeQuality.value.demRequestedPointCount ?? 0)}`
  return `${status}（${sampled}/${eligible} 条，高程点 ${pts}）`
})
const maxSlopeText = computed(() => {
  const best = Math.max(Number(slopeQuality.value.inclineMaxPercent ?? 0), Number(slopeQuality.value.demMaxSampledPercent ?? 0))
  return best > 0 ? `${best.toFixed(1)}%` : '—'
})

watch(
  () => taskStore.taskId,
  () => {
    activeTab.value = 'summary'
  },
)

watch(
  () => mapStore.selectedCandidateId,
  (id) => {
    if (id) activeTab.value = 'candidates'
  },
)

async function retry() {
  await taskStore.reloadTask()
}

async function exportReport(format: ReportExportFormat): Promise<void> {
  if (!result.value || exporting.value) return
  exporting.value = format
  exportError.value = null
  try {
    const { blob, filename } = await downloadTaskReport(result.value.taskId, format)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (error) {
    exportError.value = apiErrorMessage(error)
  } finally {
    exporting.value = null
  }
}
</script>

<template>
  <div class="result-panel">
    <template v-if="result">
      <header class="rp-head">
        <div class="rp-title-row">
          <h1 class="rp-title">{{ result.displayName }}</h1>
          <span v-if="result.dataMode.effectiveDataMode === 'MOCK'" class="badge badge-orange">MOCK · 模拟数据</span>
          <span v-else class="badge badge-green">REAL · 真实数据</span>
          <span v-if="result.dataMode.fallback?.fallbackApplied" class="badge badge-amber">数据模式降级</span>
        </div>
        <div class="rp-sub">
          <span class="mono">{{ result.taskId }}</span>
          <span>生成于 {{ formatTime(result.generatedAt) }}</span>
          <span class="rp-param-badge">建议新增 {{ suggestedCount }} 家 · 半径 {{ formatNumber(result.metrics.coverage.thresholdMeters, 0) }} m</span>
        </div>
        <div class="rp-export" aria-label="导出报告">
          <span class="rp-export-label">导出报告</span>
          <button class="btn btn-ghost btn-sm" type="button" :disabled="exporting !== null" data-testid="export-md" @click="exportReport('md')">
            {{ exporting === 'md' ? '导出中…' : 'Markdown' }}
          </button>
          <button class="btn btn-ghost btn-sm" type="button" :disabled="exporting !== null" data-testid="export-docx" @click="exportReport('docx')">
            {{ exporting === 'docx' ? '导出中…' : 'Word' }}
          </button>
          <button class="btn btn-ghost btn-sm" type="button" :disabled="exporting !== null" data-testid="export-pdf" @click="exportReport('pdf')">
            {{ exporting === 'pdf' ? '导出中…' : 'PDF' }}
          </button>
          <span v-if="exportError" class="rp-export-error" role="alert">{{ exportError }}</span>
        </div>
      </header>

      <nav class="rp-tabs tabs" aria-label="结果视图">
        <button v-for="tab in tabs" :key="tab.key" type="button" class="tab" :class="{ active: activeTab === tab.key }" @click="activeTab = tab.key">
          {{ tab.label }}
          <span v-if="tab.count !== null" class="tab-count">{{ tab.count }}</span>
        </button>
        <span v-if="taskStore.loadingResult" class="rp-loading-hint"><span class="spinner"></span> 刷新中</span>
      </nav>

      <div class="rp-body scroll-thin">
        <!-- 摘要 -->
        <template v-if="activeTab === 'summary'">
          <MetricSummary :result="result" />

          <section class="rp-card card explanation-card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">AI</span> 解读</div>
              <span v-if="result.explanation.llmUsed" class="badge badge-purple">DeepSeek 润色 · 数字证据校验通过</span>
              <span v-else class="badge badge-gray">确定性模板解释 · 数字绑定证据</span>
            </header>
            <p class="narration">{{ result.explanation.narration }}</p>
            <p v-if="result.explanation.warning" class="field-hint">{{ result.explanation.warning }}</p>
            <p class="field-hint">
              校验方式：{{ result.explanation.validation }}。LLM 只组织语言，不计算覆盖率、距离、评分或优化解；凡证据包中不存在的数字都会被拒绝。
            </p>
          </section>

          <section class="rp-card card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">▥</span> 候选点评分（Top 10）</div>
              <span class="badge badge-green">绿色 = 组合优化选中</span>
            </header>
            <AnalysisChart kind="candidates" />
            <p class="field-hint">评分由「需求密度 / 覆盖缺口 / 道路可达性」按行业配置权重加权；缺失维度不可用并重新归一化。单点名次与组合优化选中是两种口径。</p>
          </section>

          <section v-if="walkingMode" class="rp-card card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">WALK</span> 真实步行路网多目标评价</div>
              <span class="badge badge-green">{{ walking?.analysisMode === 'WALKING_NETWORK' ? '主模型口径' : '降级' }}</span>
            </header>
            <p class="narration">
              {{ walking?.dataQuality?.status }} · 道路要素 {{ walking?.dataQuality?.roadFeatureCount }}（可步行 {{ walking?.dataQuality?.eligibleWalkFeatureCount }}）·
              排除穿水无桥边 {{ walking?.dataQuality?.waterBlockedEdgeCount ?? 0 }} · 排除铁路/围栏交叉边 {{ walking?.dataQuality?.barrierBlockedEdgeCount ?? 0 }}
            </p>
            <div class="env-grid">
              <div><span>需求点吸附</span><b>{{ walking?.demandSnap?.snappedCount }} / {{ walking?.demandSnap?.count }}（{{ Math.round(Number(walking?.demandSnap?.snapRatio ?? 0) * 100) }}%）</b></div>
              <div><span>药店吸附</span><b>{{ walking?.facilitySnap?.snappedCount }} / {{ walking?.facilitySnap?.count }}</b></div>
              <div><span>候选点吸附</span><b>{{ walking?.candidateSnap?.snappedCount }} / {{ walking?.candidateSnap?.count }}</b></div>
              <div><span>最大吸附距离</span><b>{{ formatNumber(Number(walking?.demandSnap?.maxSnapDistanceMeters ?? 0), 0) }} m（需求）</b></div>
              <div><span>现状路网覆盖率</span><b>{{ formatNumber(Number(walking?.baselineNetworkCoverageRatio ?? 0) * 100, 1) }}%</b></div>
              <div><span>选中后路网覆盖率</span><b>{{ formatNumber(Number(walking?.selectedEvaluation?.afterCoverageRatio ?? 0) * 100, 1) }}%</b></div>
              <div><span>平均出行距离</span><b>{{ formatNumber(Number(walking?.selectedEvaluation?.baselineMeanTravelMeters ?? 0), 0) }} → {{ formatNumber(Number(walking?.selectedEvaluation?.afterMeanTravelMeters ?? 0), 0) }} m</b></div>
              <div><span>最差出行距离</span><b>{{ formatNumber(Number(walking?.selectedEvaluation?.baselineWorstTravelMeters ?? 0), 0) }} → {{ formatNumber(Number(walking?.selectedEvaluation?.afterWorstTravelMeters ?? 0), 0) }} m</b></div>
              <div><span>与既有服务重叠</span><b>{{ formatNumber(Number(walking?.selectedEvaluation?.overlapWithExistingRatio ?? 0) * 100, 1) }}%</b></div>
              <div><span>候选间路网距离均值</span><b>{{ walking?.selectedEvaluation?.pairwiseRoadDistanceMetersMean === null ? '跨分量不可达/不足两对' : `${formatNumber(Number(walking?.selectedEvaluation?.pairwiseRoadDistanceMetersMean), 0)} m` }}</b></div>
              <div><span>坡度来源</span><b>{{ slopeSourceText }}</b></div>
              <div><span>DEM 坡度采样</span><b>{{ demStatusText }}</b></div>
              <div><span>最大推算坡度</span><b>{{ maxSlopeText }}</b></div>
            </div>
            <p class="field-hint">目标阶段：{{ (result.optimization?.objectiveStages ?? []).join(' → ') }}。数据质量限制与未吸附点均保留在指标中，不以直线距离替代缺失步行距离。</p>
            <ul v-if="walking?.warnings?.length" class="reason-list"><li v-for="(w, i) in walking.warnings" :key="i">{{ w }}</li></ul>
          </section>

          <section class="rp-card card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">ENV</span> 环境摘要与数据口径</div>
              <span class="badge" :class="result.environment.dataMode === 'MOCK' ? 'badge-orange' : 'badge-gray'">{{ result.environment.dataMode }}</span>
            </header>
            <p class="narration">{{ result.environment.summary }}</p>
            <div class="env-grid">
              <div><span>道路长度</span><b>{{ formatNumber(result.environment.roadLengthKilometers, 2) }} km</b></div>
              <div><span>道路密度</span><b>{{ formatNumber(result.environment.roadDensityKmPerKm2, 2) }} km/km²</b></div>
              <div><span>水系要素</span><b>{{ result.environment.waterFeatureCount }} 个</b></div>
              <div><span>桥梁 / 隧道标签</span><b>{{ result.environment.bridgeCount }} / {{ result.environment.tunnelCount }} 个 way</b></div>
            </div>
            <div class="info-box">
              <b>{{ walkingMode ? '面积覆盖率仅为欧氏缓冲参照；主选址为真实步行路网口径。' : '覆盖主口径是欧氏距离缓冲区（显式降级）。' }}</b>{{ result.environment.networkCoverageNote }}
              <template v-if="result.metrics.networkAccessibility?.available && !walkingMode">
                真实 OSM 路网最短路径可达性仅作为辅助指标单独披露，不等于真实步行时间，也不替换主优化解。
              </template>
            </div>
          </section>

          <TaskPlanCard v-if="result.taskPlan" :plan="result.taskPlan" />

          <section v-if="taskStore.error || taskStore.loadingResult" class="soft-note">
            <span v-if="taskStore.loadingResult"><span class="spinner"></span> 正在刷新结果…</span>
            <span v-if="taskStore.error">{{ taskStore.error }} <button class="link-btn" type="button" @click="retry">重试</button></span>
          </section>
        </template>

        <!-- 候选点 -->
        <template v-else-if="activeTab === 'candidates'">
          <CandidateList />
          <CandidateDetail />
        </template>

        <!-- 方案对比 -->
        <template v-else-if="activeTab === 'whatif'">
          <section class="rp-card card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">⇄</span> What-if 方案比较（MCLP）</div>
              <span class="badge badge-blue">同一数据快照与口径</span>
            </header>
            <WhatIfTable
              :scenarios="result.whatIf"
              :baseline-ratio="result.metrics.demandProxy.baselineCoverageRatio"
              :total-demand-weight="result.metrics.demandProxy.totalDemandWeight"
              :baseline-covered-weight="result.metrics.demandProxy.baselineCoveredWeight"
              :requested-count="activeCount"
            />
          </section>
          <section class="rp-card card">
            <header class="rp-card-head">
              <div class="section-title"><span class="step">▥</span> 方案对比图（需求代理覆盖率）</div>
            </header>
            <AnalysisChart kind="whatif" />
            <p class="field-hint">What-if 的数值以每个方案返回的 analysisMode 为准：步行路网模式为路网最短路口径，欧氏降级模式为欧氏代理需求口径；两者不可混用。该图不是真实人口覆盖率或面积覆盖率。</p>
          </section>
        </template>

        <!-- 数据质量 -->
        <template v-else>
          <DataQualityNotice />
        </template>
      </div>
    </template>

    <!-- 无结果：加载 / 进行中 / 失败 / 取消 -->
    <template v-else-if="task">
      <div class="rp-state scroll-thin">
        <template v-if="task.status === 'FAILED'">
          <div class="state-card fail card">
            <div class="state-icon fail">!</div>
            <h2>{{ statusText }}</h2>
            <div class="state-code mono">{{ task.error?.code }}</div>
            <p class="state-message">{{ task.error?.message }}</p>
            <p v-if="task.error?.stage" class="field-hint">失败阶段：{{ task.error.stage }}</p>
            <div v-if="task.error?.details && Object.keys(task.error.details).length" class="details-box">
              <div class="small strong">错误详情</div>
              <pre>{{ JSON.stringify(task.error.details, null, 2) }}</pre>
            </div>
            <div class="info-box">
              失败任务不会伪装成功，也不会静默回退模拟数据。请根据错误码调整参数或数据模式后重新创建任务；本任务的失败状态与错误信息已记录在右侧与左侧过程事件中。
            </div>
            <div v-if="taskStore.actionError || taskStore.error" class="error-box">{{ taskStore.actionError || taskStore.error }}</div>
            <button class="btn btn-sm" type="button" @click="retry">重新查询任务</button>
          </div>
        </template>
        <template v-else-if="task.status === 'CANCELLED'">
          <div class="state-card card">
            <div class="state-icon cancel">■</div>
            <h2>任务已取消</h2>
            <p class="state-message">取消采用协作式标志：任务在安全检查点停止，后续阶段与事件不会再发布。取消后的任务不可恢复。</p>
            <p class="field-hint">取消时的阶段：{{ task.currentStage }} · 完成时间 {{ formatTime(task.finishedAt) }}</p>
          </div>
        </template>
        <template v-else-if="task.status === 'WAITING_CLARIFICATION'">
          <div class="state-card card">
            <div class="state-icon wait">?</div>
            <h2>等待补充参数</h2>
            <p class="state-message">系统不会为缺失的关键参数编造安全默认值。请在左侧澄清表单中填写答案，提交后同一任务会继续执行，完成后结果将自动出现在这里。</p>
            <ul class="state-list">
              <li v-for="field in task.clarification?.fields ?? []" :key="field.parameterName">{{ field.reason }}：{{ field.question }}</li>
            </ul>
          </div>
        </template>
        <template v-else>
          <div class="state-card card">
            <div class="state-icon running"><span class="spinner"></span></div>
            <h2>{{ statusText }}</h2>
            <p class="state-message">
              任务正在后台执行：<b>{{ task.currentStage }}</b>。<br />
              不会伪造执行百分比，进度以阶段与过程事件为准；SSE 断线不会影响后台任务，重连后会自动恢复状态。
            </p>
            <div class="indeterminate"><i></i></div>
            <div v-if="task.dataModeFallback?.fallbackApplied" class="warn-box">数据模式已降级为 MOCK：{{ task.dataModeFallback.reason }}</div>
            <p v-if="taskStore.loadingResult" class="field-hint"><span class="spinner"></span> 任务已完成，正在加载结果与图层…</p>
            <div v-if="taskStore.error" class="error-box">
              {{ taskStore.error }} <button class="link-btn" type="button" @click="retry">重试</button>
            </div>
          </div>
        </template>
      </div>
    </template>

    <!-- 无任务 -->
    <template v-else>
      <div class="rp-empty">
        <div class="rp-empty-art" aria-hidden="true">
          <svg viewBox="0 0 64 64" width="54" height="54" fill="none" stroke="currentColor" stroke-width="1.4">
            <rect x="7" y="11" width="50" height="42" rx="7" stroke="#93c5fd" fill="#eff6ff" />
            <path d="M15 42 24 31l7 6 8-11 10 16" stroke="#2563eb" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
            <circle cx="43" cy="23" r="3.5" fill="#f59e0b" stroke="#ffffff" />
            <circle cx="24" cy="31" r="2.4" fill="#dc2626" stroke="#ffffff" />
            <path d="M15 18h14" stroke="#64748b" stroke-linecap="round" />
          </svg>
        </div>
        <h2>分析结果将在这里呈现</h2>
        <p class="rp-empty-lead">完成一次药店覆盖分析后，右侧会按「摘要 / 候选点 / 方案对比 / 数据与口径」展示可复算的决策证据。</p>
        <ul class="rp-empty-list">
          <li><b>摘要：</b>面积覆盖率（分子/分母/半径口径）、需求代理基线、MCLP 推荐与模型推算的代理覆盖率变化。</li>
          <li><b>候选点：</b>单点评分分项与权重、选中来源、覆盖增益、理由、限制与 WGS84 坐标。</li>
          <li><b>方案对比：</b>新增 1 / 2 / 3 家等方案的 MCLP 结果、求解状态与假设条件。</li>
          <li><b>数据与口径：</b>数据来源、坐标转换链、质量检查、算法版本、许可署名与限制披露。</li>
        </ul>
        <div class="rp-empty-tip">
        提示：直接在左侧对话框说出区域和需求（如“分析南山区药店覆盖，推荐 3 家，服务半径 800 米”），Agent 会解析区域并在地图定位、回显参数；点击「开始分析」或回复“开始分析”确认后才会创建任务。
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.result-panel {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #ffffff;
}
.rp-head {
  flex: none;
  padding: 12px 14px 9px;
  border-bottom: 1px solid var(--border);
  background: #ffffff;
}
.rp-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.rp-title {
  font-size: 16px;
  font-weight: 800;
  letter-spacing: 0.01em;
  color: #0f172a;
  margin: 0 4px 0 0;
}
.rp-sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  margin-top: 4px;
  font-size: 10.5px;
  color: var(--muted);
}
.rp-export {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-top: 7px;
}
.rp-export-label {
  font-size: 10px;
  font-weight: 700;
  color: var(--muted);
}
.rp-export .btn {
  height: 24px;
  padding: 0 8px;
  font-size: 10.5px;
}
.rp-export-error {
  font-size: 10px;
  color: var(--danger);
}
.rp-param-badge {
  background: #f1f5f9;
  border-radius: 5px;
  padding: 1px 6px;
  color: #475569;
  font-weight: 600;
}
.rp-tabs {
  flex: none;
  padding: 0 10px;
  background: #ffffff;
  align-items: center;
}
.rp-tabs .tab {
  flex: 1;
  padding: 9px 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}
.tab-count {
  display: inline-grid;
  place-items: center;
  min-width: 16px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: #e2e8f0;
  color: #64748b;
  font-size: 9.5px;
  font-weight: 700;
}
.tab.active .tab-count {
  background: #dbeafe;
  color: #1d4ed8;
}
.rp-loading-hint {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10px;
  color: var(--muted);
  white-space: nowrap;
}
.rp-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 12px 24px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: #f8fafc;
}
.rp-card {
  padding: 11px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: none;
}
.rp-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.explanation-card {
  background: #fbfdff;
}
.narration {
  margin: 0;
  font-size: 12px;
  line-height: 1.72;
  color: #334155;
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
  padding: 5px 8px;
  background: #f8fafc;
}
.env-grid span {
  font-size: 10px;
  color: var(--muted);
}
.env-grid b {
  font-size: 12px;
  color: var(--text);
  font-weight: 700;
}
.soft-note {
  font-size: 11px;
  color: var(--muted);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.rp-state {
  flex: 1;
  overflow-y: auto;
  padding: 20px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: #f8fafc;
}
.state-card {
  padding: 22px 20px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 9px;
  line-height: 1.6;
}
.state-card h2 {
  font-size: 16px;
  font-weight: 800;
  color: var(--text);
  margin: 0;
}
.state-icon {
  width: 42px;
  height: 42px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  font-weight: 800;
  font-size: 18px;
  background: var(--primary-soft);
  color: var(--primary);
}
.state-icon.fail {
  background: var(--danger-soft);
  color: #b91c1c;
  border: 1px solid #fecaca;
}
.state-icon.cancel {
  background: #f1f5f9;
  color: #64748b;
  border: 1px solid var(--border);
  font-size: 13px;
}
.state-icon.wait {
  background: var(--warning-soft);
  color: #b45309;
  border: 1px solid #fde68a;
}
.state-icon.running {
  background: var(--primary-soft);
}
.state-code {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  border-radius: 6px;
  padding: 2px 8px;
  font-weight: 700;
  font-size: 11px;
}
.state-message {
  margin: 0;
  font-size: 12px;
  color: var(--text-2);
}
.state-list {
  margin: 0 0 0 16px;
  padding: 0;
  font-size: 11.5px;
  color: #78350f;
  line-height: 1.7;
}
.details-box {
  width: 100%;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
}
.details-box pre {
  margin: 4px 0 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: #475569;
  max-height: 180px;
  overflow: auto;
}
.indeterminate {
  width: 100%;
  height: 5px;
  border-radius: 99px;
  background: #dbeafe;
  overflow: hidden;
  position: relative;
}
.indeterminate i {
  position: absolute;
  inset: 0;
  width: 36%;
  border-radius: 99px;
  background: linear-gradient(90deg, #60a5fa, #2563eb);
  animation: slide 1.4s ease-in-out infinite;
}
@keyframes slide {
  0% {
    transform: translateX(-110%);
  }
  100% {
    transform: translateX(270%);
  }
}
.rp-empty {
  flex: 1;
  overflow-y: auto;
  padding: 30px 22px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background:
    radial-gradient(circle at 20% 10%, rgba(219, 234, 254, 0.55), transparent 45%),
    #ffffff;
}
.rp-empty-art {
  width: 74px;
  height: 74px;
  border-radius: 20px;
  background: #ffffff;
  border: 1px solid var(--border);
  display: grid;
  place-items: center;
  box-shadow: var(--shadow);
}
.rp-empty h2 {
  font-size: 16px;
  font-weight: 800;
  color: var(--text);
  margin: 4px 0 0;
}
.rp-empty-lead {
  font-size: 12px;
  line-height: 1.65;
  color: var(--text-2);
  margin: 0;
}
.rp-empty-list {
  margin: 2px 0 0 16px;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 11.5px;
  line-height: 1.6;
  color: #475569;
}
.rp-empty-list b {
  color: var(--text-2);
}
.rp-empty-tip {
  margin-top: 6px;
  padding: 8px 10px;
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 11px;
  line-height: 1.6;
  color: #64748b;
}
</style>
