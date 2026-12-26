import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { AnalysisResult } from '@/api/types'

import MetricSummary from '@/components/analysis/MetricSummary.vue'

function makeResult(overrides: Record<string, any> = {}): AnalysisResult {
  const base = {
    dataMode: { requestedDataMode: 'MOCK', effectiveDataMode: 'MOCK' },
    metrics: {
      coverage: {
        areaCoverageRatio: 0.42,
        coveredAreaSquareMeters: 42000,
        uncoveredAreaSquareMeters: 58000,
        regionAreaSquareMeters: 100000,
        facilityCount: 3,
        thresholdMeters: 800,
        denominator: '分析区域面积',
        method: '欧氏缓冲区',
      },
      demandProxy: {
        totalDemandWeight: 100,
        baselineCoveredWeight: 40,
        baselineCoverageRatio: 0.4,
        basisLabel: '代理需求权重',
      },
    },
    optimization: {
      status: 'OPTIMAL',
      selectionMethod: 'MCLP',
      hasSolution: true,
      objectiveValue: 10,
      k: 2,
    },
    parameters: {
      newFacilityCount: { effectiveValue: 2, source: 'USER_EXPLICIT' },
      serviceThresholdMeters: { effectiveValue: 800, source: 'USER_EXPLICIT' },
    },
    suggestedFacilityCount: 2,
    candidateCount: 5,
    selectedFacilityCount: 2,
  }
  return { ...base, ...overrides } as unknown as AnalysisResult
}

describe('MetricSummary', () => {
  it('MOCK 结果显示模拟数据横幅且不冒充真实数据', () => {
    const wrapper = mount(MetricSummary, { props: { result: makeResult() } })
    const text = wrapper.text()
    expect(text).toContain('MOCK / 模拟数据')
    expect(text).toContain('不代表真实药店、道路、水系、住宅或人口分布')
    expect(text).toContain('现有药店 POI')
    expect(text).not.toContain('REAL / 真实数据')
  })

  it('REAL 结果显示真实模式说明', () => {
    const result = makeResult({ dataMode: { requestedDataMode: 'REAL', effectiveDataMode: 'REAL' } })
    const text = mount(MetricSummary, { props: { result } }).text()
    expect(text).toContain('REAL / 真实数据')
    expect(text).toContain('不静默切换模拟数据')
  })

  it('新增数量为 0 时明确展示仅分析现状、未启用选址优化', () => {
    const result = makeResult({
      parameters: {
        newFacilityCount: { effectiveValue: 0, source: 'USER_EXPLICIT' },
        serviceThresholdMeters: { effectiveValue: 800, source: 'USER_EXPLICIT' },
      },
      optimization: { status: 'SKIPPED_COVERAGE_ONLY', selectionMethod: 'NONE_COVERAGE_ONLY', hasSolution: false, objectiveValue: 0, k: 0 },
      selectedFacilityCount: 0,
    })
    const text = mount(MetricSummary, { props: { result } }).text()
    expect(text).toContain('选址优化未启用')
    expect(text).toContain('仅分析现状（newFacilityCount=0）')
  })
})
