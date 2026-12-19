<script setup lang="ts">
import { BarChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import type { ECharts } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useTaskStore } from '@/stores/task'

const props = defineProps<{ kind: 'candidates' | 'whatif' }>()
const taskStore = useTaskStore()
const elRef = ref<HTMLDivElement | null>(null)
let chart: ECharts | null = null
let resizeObserver: ResizeObserver | null = null
echarts.use([BarChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const hasData = computed(() => {
  if (props.kind === 'candidates') return (taskStore.candidates?.items?.length ?? 0) > 0
  return (taskStore.result?.whatIf?.length ?? 0) > 0
})

function buildOption(): any {
  if (props.kind === 'candidates') {
    const items = [...(taskStore.candidates?.items ?? [])].sort((a, b) => a.rank - b.rank).slice(0, 10)
    return {
      animationDuration: 350,
      grid: { left: 68, right: 48, top: 8, bottom: 22 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: 'rgba(15,23,42,.93)',
        borderWidth: 0,
        textStyle: { color: '#f8fafc', fontSize: 11 },
        formatter: (params: any) => {
          const index = params?.[0]?.dataIndex ?? 0
          const item = items[index]
          if (!item) return ''
          return `${item.candidateId} · 单点评分第 ${item.rank} 名<br/>评分：${item.score.toFixed(4)}<br/>${item.selectedByOptimization ? '★ MCLP 组合优化选中' : '未入选 MCLP 推荐集'}<br/>新增覆盖代理需求权重：${item.estimatedNewDemandWeight.toFixed(2)}`
        },
      },
      xAxis: {
        type: 'value',
        min: 0,
        max: 1,
        splitNumber: 4,
        axisLabel: { fontSize: 10, color: '#64748b' },
        splitLine: { lineStyle: { color: '#eef2f7' } },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      yAxis: {
        type: 'category',
        inverse: true,
        data: items.map((item) => item.candidateId),
        axisLabel: { fontSize: 10, color: '#475569', fontFamily: 'Consolas, monospace' },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      series: [
        {
          type: 'bar',
          barWidth: 11,
          data: items.map((item) => ({
            value: Number(item.score.toFixed(4)),
            itemStyle: {
              color: item.selectedByOptimization ? '#059669' : '#f59e0b',
              borderRadius: [0, 4, 4, 0],
            },
          })),
          label: {
            show: true,
            position: 'right',
            fontSize: 9.5,
            color: '#475569',
            formatter: (params: any) => Number(params.value).toFixed(3),
          },
        },
      ],
    }
  }

  const scenarios = taskStore.result?.whatIf ?? []
  const baseline = (taskStore.result?.metrics?.demandProxy?.baselineCoverageRatio ?? 0) * 100
  return {
    animationDuration: 350,
    grid: { left: 42, right: 16, top: 30, bottom: 26 },
    legend: {
      top: 0,
      right: 0,
      itemWidth: 10,
      itemHeight: 8,
      textStyle: { fontSize: 10, color: '#64748b' },
      data: ['基线需求代理覆盖率', '新增后需求代理覆盖率'],
    },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      backgroundColor: 'rgba(15,23,42,.93)',
      borderWidth: 0,
      textStyle: { color: '#f8fafc', fontSize: 11 },
      valueFormatter: (value: any) => (value === null || value === undefined || value === '-' ? '无可行解' : `${Number(value).toFixed(2)}%`),
    },
    xAxis: {
      type: 'category',
      data: scenarios.map((s) => `新增 ${s.facilityCount} 家`),
      axisLabel: { fontSize: 10, color: '#64748b' },
      axisLine: { lineStyle: { color: '#cbd5e1' } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: 100,
      axisLabel: { fontSize: 10, color: '#64748b', formatter: '{value}%' },
      splitLine: { lineStyle: { color: '#eef2f7' } },
    },
    series: [
      {
        name: '基线需求代理覆盖率',
        type: 'bar',
        barWidth: 16,
        data: scenarios.map(() => Number(baseline.toFixed(2))),
        itemStyle: { color: '#cbd5e1', borderRadius: [3, 3, 0, 0] },
      },
      {
        name: '新增后需求代理覆盖率',
        type: 'bar',
        barWidth: 16,
        data: scenarios.map((s) => (s.hasSolution && s.coverageRatioAfter !== null ? Number((s.coverageRatioAfter * 100).toFixed(2)) : '-')),
        itemStyle: { color: '#059669', borderRadius: [3, 3, 0, 0] },
        label: {
          show: true,
          position: 'top',
          fontSize: 9.5,
          color: '#047857',
          formatter: (params: any) => (params.value === '-' ? '' : `${params.value.toFixed(1)}%`),
        },
      },
    ],
  }
}

function renderChart(): void {
  if (!elRef.value) return
  if (!chart) chart = echarts.init(elRef.value)
  if (!hasData.value) {
    chart.clear()
    return
  }
  chart.setOption(buildOption(), true)
  chart.resize()
}

watch(
  () => [props.kind, taskStore.candidates, taskStore.result],
  async () => {
    await nextTick()
    renderChart()
  },
)

onMounted(async () => {
  await nextTick()
  renderChart()
  if (typeof ResizeObserver !== 'undefined' && elRef.value) {
    resizeObserver = new ResizeObserver(() => {
      chart?.resize()
    })
    resizeObserver.observe(elRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div class="chart-wrap">
    <div v-show="hasData" ref="elRef" class="chart-canvas"></div>
    <div v-if="!hasData" class="chart-empty">{{ kind === 'candidates' ? '暂无候选点评分数据' : '暂无可比较的 What-if 方案' }}</div>
  </div>
</template>

<style scoped>
.chart-wrap {
  width: 100%;
  height: 218px;
  position: relative;
}
.chart-canvas {
  width: 100%;
  height: 100%;
}
.chart-empty {
  height: 100%;
  display: grid;
  place-items: center;
  color: var(--muted);
  font-size: 11.5px;
}
</style>
