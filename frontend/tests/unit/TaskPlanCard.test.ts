import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { TaskPlan } from '@/api/types'

import TaskPlanCard from '@/components/analysis/TaskPlanCard.vue'

function makePlan(overrides: Partial<TaskPlan> = {}): TaskPlan {
  return {
    version: 'task_plan_v1.0.0',
    createdAt: '2026-12-26T00:00:00Z',
    coverageOnly: true,
    optimizationMode: 'SKIP',
    steps: [
      {
        step: 1,
        node: 'acquire_region_data',
        title: '定位分析区域并发布数据获取事件',
        mode: 'RUN',
        status: 'PLANNED',
        reason: '定位分析区域并发布数据获取事件',
      },
      {
        step: 2,
        node: 'run_coverage_analysis',
        title: '现状药店服务半径欧氏覆盖分析',
        mode: 'RUN',
        status: 'PLANNED',
        reason: '现状药店服务半径欧氏覆盖分析',
      },
      {
        step: 3,
        node: 'run_optimization',
        title: 'MCLP / 步行路网多目标组合优化与 What-if',
        mode: 'SKIP',
        status: 'SKIPPED',
        reason: 'newFacilityCount=0：仅分析现状，跳过 MCLP / 步行路网多目标组合优化与 What-if',
      },
    ],
    dataSources: {
      requestedDataMode: 'REAL',
      primaryPOI: 'AMAP_POI',
      secondaryPOI: 'OSM_OVERPASS_PHARMACY',
      environment: 'OSM_OVERPASS_ROAD_WATER',
      sourceOrder: ['AMAP_POI', 'OSM_OVERPASS_PHARMACY'],
      switchPolicy: '高德 POI 在分析区域内无结果时动态切换到 OSM Overpass 备用真实源并披露',
    },
    layerPlan: {
      preferredOrder: ['region', 'facilities', 'coverage'],
      layerOrder: ['region', 'facilities', 'coverage', 'candidates'],
      omitted: ['roads', 'walking_slopes'],
      policy: '按实际可用数据动态排序；缺失数据层自动省略',
    },
    revision: 2,
    revisions: [
      {
        revision: 1,
        node: 'normalize_spatial_data',
        kind: 'DATA_SOURCE_SWITCH',
        reason: '高德 POI 在分析区域内无结果',
        fromSource: 'AMAP_POI',
        toSource: 'OSM_OVERPASS_PHARMACY',
        featureCount: 4,
      },
      {
        revision: 2,
        node: 'persist_result',
        kind: 'LAYER_PLAN',
        reason: '按实际可用数据动态确定图层生成顺序并省略缺失数据层',
        layerOrder: ['region', 'facilities', 'coverage'],
        omitted: ['roads', 'walking_slopes'],
      },
    ],
    note: '任务内部 GIS 节点由本计划动态编排（k=0 跳过组合优化）',
    ...overrides,
  }
}

describe('TaskPlanCard', () => {
  it('展示节点模式、数据源、修订与图层顺序', () => {
    const wrapper = mount(TaskPlanCard, { props: { plan: makePlan() } })
    const text = wrapper.text()
    expect(text).toContain('任务内执行编排')
    expect(text).toContain('task_plan_v1.0.0')
    expect(wrapper.find('[data-testid="task-plan-coverage-only"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="task-plan-revision-count"]').text()).toContain('运行期修订 2 次')

    const skipped = wrapper.find('[data-testid="task-plan-step-run_optimization"]')
    expect(skipped.text()).toContain('跳过')
    expect(skipped.text()).toContain('newFacilityCount=0')
    expect(skipped.classes()).toContain('is-skipped')
    expect(wrapper.find('[data-testid="task-plan-step-run_coverage_analysis"]').text()).toContain('执行')

    expect(text).toContain('AMAP_POI')
    expect(text).toContain('OSM_OVERPASS_PHARMACY')
    expect(text).toContain('OSM_OVERPASS_ROAD_WATER')

    const revision1 = wrapper.find('[data-testid="task-plan-revision-1"]').text()
    expect(revision1).toContain('数据源切换')
    expect(revision1).toContain('AMAP_POI → OSM_OVERPASS_PHARMACY（4 个设施）')
    const revision2 = wrapper.find('[data-testid="task-plan-revision-2"]').text()
    expect(revision2).toContain('图层顺序')
    expect(revision2).toContain('region → facilities → coverage')
    expect(revision2).toContain('未生成：roads、walking_slopes')

    const layers = wrapper.findAll('[data-testid="task-plan-layer"]')
    expect(layers.map((item) => item.text())).toEqual(['1. region', '2. facilities', '3. coverage', '4. candidates'])
  })

  it('k>0 时展示组合优化执行与无修订状态', () => {
    const plan = makePlan({
      coverageOnly: false,
      optimizationMode: 'RUN',
      revision: 0,
      revisions: [],
      dataSources: undefined,
      layerPlan: { layerOrder: ['region'], omitted: [], policy: '' },
      steps: [
        { step: 1, node: 'generate_candidates', title: '候选点生成', mode: 'RUN', reason: '生成候选点' },
        { step: 2, node: 'run_optimization', title: '组合优化', mode: 'RUN', reason: '执行 MCLP' },
      ],
    })
    const wrapper = mount(TaskPlanCard, { props: { plan } })
    const text = wrapper.text()
    expect(text).toContain('组合优化 · RUN')
    expect(wrapper.find('[data-testid="task-plan-revision-count"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="task-plan-revisions"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="task-plan-revision-0"]').exists()).toBe(false)
    expect(text).toContain('1. region')
  })

  it('展示节点级自主编排决策（LLM 重排与失败重试）', () => {
    const plan = makePlan({
      orchestration: {
        mode: 'LLM_ORCHESTRATED',
        promptVersion: 'task_orchestration_v1.0.0',
        note: '节点级自主编排：每个节点完成后由编排器在 DAG 合法后继中决定下一步',
        decisions: [
          {
            afterNode: 'orchestrate_plan',
            action: 'next',
            nextNode: 'acquire_region_data',
            deterministicNext: 'acquire_region_data',
            source: 'LLM',
            reason: '默认高德优先',
            sourcePreference: 'AUTO',
          },
          {
            afterNode: 'normalize_spatial_data',
            action: 'reorder',
            nextNode: 'select_algorithm',
            deterministicNext: 'detect_environment',
            allowedNext: ['detect_environment', 'select_algorithm'],
            source: 'LLM',
            reason: '先选择算法，把环境诊断延后到证据构建之前',
          },
          {
            afterNode: 'normalize_spatial_data',
            action: 'retry',
            source: 'LLM',
            reason: '高德数据源故障，切换 OSM 重试',
            sourcePreference: 'OSM',
            fromSource: 'AUTO',
            toSource: 'OSM',
            errorCode: 'DATA_PROVIDER_ERROR',
          },
          {
            afterNode: 'run_coverage_analysis',
            action: 'next',
            nextNode: 'generate_candidates',
            deterministicNext: 'generate_candidates',
            source: 'DETERMINISTIC',
            reason: '唯一合法后继',
          },
        ],
      },
      revisions: [
        makePlan().revisions![0],
        {
          revision: 2,
          node: 'normalize_spatial_data',
          kind: 'STEP_REORDER',
          reason: '先选择算法，把环境诊断延后',
          fromNode: 'detect_environment',
          toNode: 'select_algorithm',
          decidedBy: 'LLM',
        },
        {
          revision: 3,
          node: 'normalize_spatial_data',
          kind: 'NODE_RETRY',
          reason: '高德数据源故障，切换 OSM 重试',
          fromSource: 'AUTO',
          toSource: 'OSM',
          errorCode: 'DATA_PROVIDER_ERROR',
          decidedBy: 'LLM',
        },
      ],
    })
    const wrapper = mount(TaskPlanCard, { props: { plan } })
    const text = wrapper.text()
    expect(wrapper.find('[data-testid="task-plan-orchestration-count"]').text()).toContain('节点级自主编排 4 步')
    expect(wrapper.find('[data-testid="task-plan-orchestration-count"]').text()).toContain('LLM 3')
    expect(wrapper.find('[data-testid="task-plan-orchestration"]').exists()).toBe(true)
    const reorder = wrapper.find('[data-testid="task-plan-decision-1"]').text()
    expect(reorder).toContain('LLM')
    expect(reorder).toContain('重排')
    expect(reorder).toContain('原定 detect_environment')
    expect(reorder).toContain('select_algorithm')
    const retry = wrapper.find('[data-testid="task-plan-decision-2"]').text()
    expect(retry).toContain('重试')
    expect(retry).toContain('DATA_PROVIDER_ERROR')
    expect(retry).toContain('OSM')
    expect(wrapper.find('[data-testid="task-plan-decision-3"]').text()).toContain('确定性')
    const revision2 = wrapper.find('[data-testid="task-plan-revision-2"]').text()
    expect(revision2).toContain('节点重排')
    expect(revision2).toContain('原定 detect_environment → 改为先执行 select_algorithm')
    const revision3 = wrapper.find('[data-testid="task-plan-revision-3"]').text()
    expect(revision3).toContain('失败重试')
    expect(revision3).toContain('AUTO → OSM')
    expect(text).toContain('高德数据源故障')
  })
})
