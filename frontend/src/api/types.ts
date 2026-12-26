/** 与《05-API接口设计文档》及后端实现保持一致的类型定义。 */

export interface ApiEnvelope<T> {
  success: boolean
  data: T
  requestId: string
}

export interface ApiErrorBody {
  success: false
  code: string
  message: string
  details: Record<string, any>
  requestId: string
}

export type DataMode = 'REAL' | 'MOCK'
export type EffectiveDataMode = 'REAL' | 'MOCK'
export type TaskStatus = 'QUEUED' | 'RUNNING' | 'WAITING_CLARIFICATION' | 'COMPLETED' | 'FAILED' | 'CANCELLED'
export type RegionType = 'ADMINISTRATIVE' | 'ADDRESS_BUFFER' | 'USER_DRAWING'
export type CoordinateSystem = 'WGS84' | 'GCJ02'
export type ParameterSource = 'USER_EXPLICIT' | 'LLM_PARSED' | 'AUTO_ESTIMATED' | 'APPLICATION_DEFAULT'
export type ValidationStatus = 'PENDING' | 'VALID' | 'INVALID' | 'NEEDS_CONFIRMATION'
export type QualityStatus = 'GOOD' | 'DEGRADED' | 'INSUFFICIENT'

export interface GeoJSONGeometry {
  type: string
  coordinates: any
}

export interface GeoJSONFeature {
  type: 'Feature'
  geometry: GeoJSONGeometry | null
  properties: Record<string, any> | null
}

export interface GeoJSONFeatureCollection {
  type: 'FeatureCollection'
  features: GeoJSONFeature[]
}

export interface RegionRecord {
  regionId: string
  regionType: RegionType
  geometryType: 'Polygon' | 'MultiPolygon'
  geometry: GeoJSONGeometry
  coordinateSystem: CoordinateSystem
  internalCrs: string
  metricCrs: string
  source: string
  sourceCoordinateSystem: CoordinateSystem
  sourceCrs: string
  transformationApplied: string[]
  repairOperations: string[]
  warnings: string[]
  areaSquareMeters: number
  centroid: [number, number]
  bbox: [number, number, number, number]
  vertexCount: number
  name?: string | null
  city?: string | null
  formattedAddress?: string | null
  adcode?: string | null
  radiusMeters?: number | null
  sourceProvider: string
  locationSource?: 'BROWSER_GPS' | 'MAP_POI' | 'ADDRESS' | null
  locationName?: string | null
  locationAccuracyMeters?: number | null
  placeId?: string | null
  createdAt: string
}

export interface GeocodeResult {
  longitude: number
  latitude: number
  coordinateSystem: CoordinateSystem
  formattedAddress: string
  provider: string
  adcode?: string | null
  city?: string | null
  district?: string | null
  level?: string | null
}

export interface ParameterValue {
  value: any
  source: ParameterSource
  userConfirmed: boolean
  validationStatus: ValidationStatus
  effectiveValue: any
  validationMessage?: string | null
}

export interface ClarificationField {
  parameterName: string
  question: string
  reason: string
  suggestedValue?: any
  minimum?: number | null
  maximum?: number | null
  unit?: string | null
  allowedValues?: any[] | null
}

export interface ClarificationState {
  required: boolean
  fields: ClarificationField[]
  message: string
}

export interface TaskError {
  code: string
  message: string
  details: Record<string, any>
  stage?: string | null
}

export interface DataModeFallback {
  fallbackApplied: boolean
  requestedDataMode: DataMode
  effectiveDataMode: EffectiveDataMode
  reason: string
  failedCode?: string
  occurredAt?: string
}

export interface TaskRecord {
  taskId: string
  sessionId: string
  threadId: string
  status: TaskStatus
  applicationType: string
  regionId: string
  userPrompt: string
  requestedDataMode: DataMode
  effectiveDataMode: EffectiveDataMode | null
  currentStage: string
  progress: number | null
  createdAt: string
  updatedAt: string
  startedAt?: string | null
  finishedAt?: string | null
  error?: TaskError | null
  clarification?: ClarificationState | null
  parameters?: Record<string, ParameterValue> | null
  dataModeFallback?: DataModeFallback | null
  warnings: string[]
}

export interface CreateAnalysisPayload {
  sessionId?: string
  region: { regionId: string }
  applicationType: string
  userPrompt: string
  analysisConfig?: Record<string, { value: any; source?: string; userConfirmed?: boolean }>
  /** 对话解析并已确认的 LLM_PARSED 参数（纯值）；与 analysisConfig（USER_EXPLICIT）分开保留来源 */
  parsedParameters?: Record<string, any>
  dataMode?: DataMode
}

export interface CreateAnalysisResponse {
  taskId: string
  status: TaskStatus
  createdAt: string
  sessionId: string
  requestedDataMode: DataMode
  progress: null
}

export interface EventEnvelope {
  eventId: string
  taskId: string
  eventType: string
  timestamp: string
  data: Record<string, any>
}

export interface CoverageMetrics {
  areaCoverageRatio: number
  coveredAreaSquareMeters: number
  uncoveredAreaSquareMeters: number
  regionAreaSquareMeters: number
  facilityCount: number
  thresholdMeters: number
  distanceType: string
  denominator: string
  method: string
  algorithmName: string
  algorithmVersion: string
  metricCrs: string
  coverageGeometryType?: string
  uncoveredGeometryType?: string
}

export interface DemandProxyMetrics {
  basis: string
  basisLabel: string
  isProxy: boolean
  notPopulation: boolean
  demandPointCount: number
  spacingMeters: number
  anchorCount: number
  totalDemandWeight: number
  totalUncoveredWeight?: number
  baselineCoveredWeight: number
  baselineCoveredPoints?: number
  baselineCoverageRatio: number
  warnings?: string[]
}

export interface McplpSummary {
  algorithmName: string
  algorithmVersion: string
  solver: string
  status: string
  hasSolution: boolean
  objectiveValue: number
  objectiveUnit: string
  selectedIndices?: number[]
  selectedCount: number
  k: number
  solveTimeMs: number
  wallTimeSeconds?: number
  gap: number | null
  solverStatusRaw?: string
  message: string
  candidateCount: number
  demandCount: number
  demandCoveredCount?: number
  modelScale?: number
  constraints?: Record<string, any>
  selectionMethod?: string
  selectedCandidateIds?: string[]
  analysisMode?: string
  objectiveStages?: string[]
  stagesCompleted?: string[]
  objectiveBreakdown?: Record<string, any>
  candidateShortfall?: number
  selectionShortfall?: number
}

export interface WhatIfScenario {
  facilityCount: number
  selectedCount: number
  selectedCandidateIds: string[]
  status: string
  hasSolution: boolean
  objectiveValue: number
  newlyCoveredWeight: number
  baselineCoveredWeight: number
  totalDemandWeight: number
  coverageRatioBefore: number
  coverageRatioAfter: number | null
  improvement: number | null
  solveTimeMs: number
  gap: number | null
  solver: string
  assumption: string
  analysisMode?: string
  meanTravelBeforeMeters?: number | null
  meanTravelAfterMeters?: number | null
  meanTravelImprovementMeters?: number | null
  worstTravelBeforeMeters?: number | null
  worstTravelAfterMeters?: number | null
  worstTravelImprovementMeters?: number | null
  overlapWithExistingRatio?: number | null
}

export interface ScoreComponent {
  raw: number | null
  normalized: number | null
  weightOriginal: number
  weightApplied: number
  weighted: number
  available: boolean
  unit: string
}

export interface CandidateItem {
  candidateId: string
  longitude: number
  latitude: number
  coordinateSystem: string
  score: number
  rank: number
  singlePointRank: number
  selectionGroup: 'MCLP' | 'NOT_SELECTED'
  selectedByOptimization: boolean
  optimizationRank: number | null
  scoreBreakdown: Record<string, ScoreComponent>
  estimatedNewDemandWeight: number
  estimatedNewDemandPoints: number
  nearestExistingDistanceMeters: number | null
  roadDistanceMeters: number | null
  reasons: string[]
  limitations: string[]
  generationSource?: string
  locationNature?: string
  candidateIndex?: number
  walkingSnapped?: boolean
  walkingSnapDistanceMeters?: number | null
  walkingSnapReason?: string | null
  roadNetworkGainWeightStandalone?: number
  roadNetworkOverlapWithExistingWeight?: number
  nearestExistingRoadNetworkDistanceMeters?: number | null
  recommendationMetrics?: Record<string, any>
}

export interface WalkingAccessibility {
  available?: boolean
  status?: string
  method?: string
  version?: string
  analysisMode?: string
  baselineNetworkCoverageRatio?: number
  baselineCoveredWeight?: number
  totalDemandWeight?: number
  baselineTravel?: Record<string, any>
  demandSnap?: Record<string, any>
  facilitySnap?: Record<string, any>
  candidateSnap?: Record<string, any>
  dataQuality?: Record<string, any>
  selectedEvaluation?: Record<string, any>
  demStatus?: string
  demSampledEdgeCount?: number
  slopeSourceCounts?: Record<string, number>
  realTimeTrafficModeled?: boolean
  trafficDataStatus?: string
  trafficObservedAt?: string | null
  trafficMatchedEdgeCount?: number
  trafficFactorMax?: number
  trafficNote?: string
  warnings?: string[]
  [key: string]: any
}

export interface ScoringInfo {
  version: string
  weightsOriginal: Record<string, number>
  weightsApplied: Record<string, number>
  unavailableDimensions: string[]
  note: string
}

export interface CandidateAuditStage {
  stage: string
  executed: boolean
  count: number | null
  reason?: string | null
}

export interface CandidateAudit {
  rawCandidateCount: number | null
  afterRegionFilterCount: number | null
  afterConstraintFilterCount: number | null
  afterDeduplicationCount: number | null
  afterGeometryValidationCount: number | null
  finalCandidateCount: number | null
  mclpInputCandidateCount: number | null
  mclpSelectedCount: number | null
  filterReasonCounts?: Record<string, number>
  filterReasons?: Record<string, number>
  stages?: CandidateAuditStage[]
  fallbackUsed?: boolean
  notes?: string
  [key: string]: any
}

export interface CandidatePayload {
  taskId: string
  coordinateSystem: string
  coordinateSemantic: string
  items: CandidateItem[]
  candidateCount?: number
  suggestedFacilityCount?: number
  suggestedFacilityCountSource?: string
  suggestedFacilityCountRationale?: string
  selectedFacilityCount?: number
  candidateAudit?: CandidateAudit
  analysisMode?: string
  optimizationModel?: string
  walkingAccessibility?: WalkingAccessibility
  candidateShortfall?: number
  selectionShortfall?: number
  selectionMethod: string
  algorithmName: string
  algorithmVersion: string
  optimizationStatus: string
  optimizationSummary: McplpSummary
  optimizationMessage: string
  selectedCandidateIds: string[]
  selectedCount: number
  requestedFacilityCount: number
  whatIf: WhatIfScenario[]
  scoring: ScoringInfo
  demandGrid: DemandProxyMetrics
  baselineCoverageRatio: number
  limitations: string[]
  generatedAt: string
}

export interface DatasetMetadata {
  datasetId: string
  datasetType: string
  provider: string
  fetchedAt: string
  dataMode: string
  sourceCrs: string
  sourceCoordinateSystem: string
  internalCrs: string
  transformationApplied: string[]
  featureCount: number
  qualityStatus: QualityStatus
  warnings: string[]
  licenseMetadata: Record<string, any>
  rawReference?: string | null
  clipApplied?: boolean
  meta?: Record<string, any>
}

export interface QualityReport {
  overallStatus: QualityStatus
  isMock: boolean
  requestedDataMode: DataMode
  effectiveDataMode: EffectiveDataMode
  fallback: DataModeFallback | null
  dataModeDisclosure: string
  datasets: DatasetMetadata[]
  /** 每个数据集的真实来源/获取方式/状态/时间/完整性（来自后端 dataQuality.provenance） */
  provenance?: Array<Record<string, any>>
  checks: Array<{ name: string; status: string; note?: string; [key: string]: any }>
  warnings: string[]
}

export interface AlgorithmInfo {
  role: string
  name: string
  version: string
  config: Record<string, any>
}

export interface ReportSection {
  heading: string
  paragraphs: string[]
}

export interface ReportData {
  title: string
  applicationType: string
  templateVersion: string
  summary: string
  sections: ReportSection[]
  markdown: string
}

export interface ExplanationData {
  summary: string
  narration: string
  llmUsed: boolean
  validation: string
  warning?: string | null
  rejectedNumbers?: string[]
}

export interface RegionSummary {
  regionId: string
  regionType: RegionType
  geometryType: string
  name?: string | null
  city?: string | null
  adcode?: string | null
  areaSquareMeters: number
  centroid: [number, number]
  bbox: [number, number, number, number]
  source: string
  sourceProvider: string
  sourceCoordinateSystem: string
  coordinateSystem: string
  internalCrs: string
  metricCrs: string
  transformationApplied: string[]
  repairOperations: string[]
  warnings: string[]
  radiusMeters?: number | null
  formattedAddress?: string | null
}

export interface EnvironmentSummary {
  areaSquareKilometers: number
  roadLengthKilometers: number
  roadDensityKmPerKm2: number
  roadFeatureCount: number
  waterFeatureCount: number
  waterAreaSquareKilometers: number
  waterLengthKilometers: number
  bridgeCount: number
  tunnelCount: number
  network: Record<string, any>
  networkCoverageEnabled: boolean
  networkCoverageNote: string
  bridgeEvidenceNote: string
  dataMode: string
  warnings: string[]
  summary: string
  networkSummary?: string
}

export interface ParameterCatalogItem {
  name: string
  type: string
  description: string
  required: boolean
  default: any
  minimum?: number
  maximum?: number
  unit?: string
}

export interface PostValidationCheck {
  name: string
  passed: boolean
}

export interface PostValidationIssue {
  check: string
  message: string
  details?: Record<string, any>
}

export interface PostValidationReport {
  version: string
  passed: boolean
  fallbackApplied: boolean
  fallbackReason?: string
  checks: PostValidationCheck[]
  errors: PostValidationIssue[]
}

export interface TaskAuditEntry {
  seq: number
  taskId: string
  at: string
  stage: string
  kind: string
  model?: string | null
  temperature?: number | null
  seed?: number | null
  promptVersion?: string | null
  attempts?: number
  validation?: { status?: string; passed?: boolean; fallbackApplied?: boolean; errors?: any[] } | string | null
  tokenUsage?: Record<string, any> | null
  rawOutput?: string | null
  stage_label?: string
  [key: string]: any
}

export interface TaskAuditLog {
  count: number
  entries: TaskAuditEntry[]
}

export interface AnalysisResult {
  taskId: string
  applicationType: string
  displayName: string
  generatedAt: string
  summary: string
  report: ReportData
  explanation: ExplanationData
  region: RegionSummary
  parameters: Record<string, ParameterValue>
  parameterCatalog: ParameterCatalogItem[]
  metrics: {
    coverage: CoverageMetrics
    demandProxy: DemandProxyMetrics
    optimization: McplpSummary & { selectionMethod?: string; selectedCandidateIds?: string[] }
    whatIf: WhatIfScenario[]
    /** 真实 OSM 路网最短路径辅助指标（不替换欧氏主覆盖口径） */
    networkAccessibility?: {
      available?: boolean
      status?: string
      method?: string
      thresholdMeters?: number
      note?: string
      [key: string]: unknown
    }
    facilityCounts?: {
      suggestedFacilityCount?: number
      candidateCount?: number
      selectedFacilityCount?: number
      requestedFacilityCount?: number
    }
    walkingAccessibility?: WalkingAccessibility
  }
  environment: EnvironmentSummary
  dataMode: {
    requestedDataMode: DataMode
    effectiveDataMode: EffectiveDataMode
    fallback: DataModeFallback | null
    disclosure: string
  }
  dataQuality: QualityReport
  datasets: DatasetMetadata[]
  algorithms: AlgorithmInfo[]
  limitations: string[]
  scoring: ScoringInfo
  optimization: McplpSummary & { selectionMethod?: string; selectedCandidateIds?: string[] }
  whatIf: WhatIfScenario[]
  selectedCandidateIds: string[]
  suggestedFacilityCount?: number
  suggestedFacilityCountSource?: string | null
  suggestedFacilityCountRationale?: string | null
  candidateCount?: number
  selectedFacilityCount?: number
  candidateAudit?: CandidateAudit
  evidence: Record<string, any>
  /** 阶段 4：确定性后置校验报告 */
  postValidation?: PostValidationReport | null
  /** 阶段 4：任务审计日志（LLM 原始输出/模型参数/token/校验与回退） */
  audit?: TaskAuditLog | null
  /** 任务内部 GIS 节点动态编排计划（节点模式 / 数据源 / 图层顺序 / 运行期修订） */
  taskPlan?: TaskPlan | null
}

export interface TaskPlanStep {
  step: number
  node: string
  title: string
  mode: 'RUN' | 'BASELINE_ONLY' | 'SKIP' | string
  status?: string
  reason: string
}

export interface TaskPlanRevision {
  revision: number
  at?: string
  node: string
  kind: string
  reason: string
  fromSource?: string
  toSource?: string
  featureCount?: number
  semantics?: string
  fromNode?: string
  toNode?: string
  decidedBy?: string
  deferredNodes?: string[]
  errorCode?: string
  errorMessage?: string
  sourcePreference?: string
  layerOrder?: string[]
  omitted?: string[]
  [key: string]: any
}

export interface TaskPlanLayerPlan {
  preferredOrder?: string[]
  policy?: string
  layerOrder: string[]
  omitted: string[]
  arrangedAt?: string
}

export interface TaskPlan {
  version: string
  createdAt?: string
  coverageOnly?: boolean
  optimizationMode?: string
  steps: TaskPlanStep[]
  dataSources?: {
    requestedDataMode?: string
    primaryPOI?: string
    secondaryPOI?: string | null
    environment?: string
    sourceOrder?: string[]
    switchPolicy?: string
    [key: string]: any
  }
  /** 任务内节点级自主编排：模式、决策记录与版本（LLM 不可用时为 DETERMINISTIC） */
  orchestration?: TaskPlanOrchestration
  layerPlan?: TaskPlanLayerPlan
  revision?: number
  revisions?: TaskPlanRevision[]
  note?: string
}

export interface TaskPlanOrchestrationDecision {
  at?: string
  afterNode: string
  action?: string
  nextNode?: string | null
  deterministicNext?: string | null
  allowedNext?: string[]
  source?: 'LLM' | 'DETERMINISTIC' | string
  reason?: string
  sourcePreference?: string
  fromSource?: string
  toSource?: string | null
  errorCode?: string
  errorMessage?: string
  fallbackReason?: string | null
  promptVersion?: string
  model?: string | null
  elapsedMs?: number
  [key: string]: any
}

export interface TaskPlanOrchestration {
  mode?: string
  promptVersion?: string
  note?: string
  decisions?: TaskPlanOrchestrationDecision[]
  [key: string]: any
}

export interface LayerMeta {
  layerId: string
  layerType: string
  title: string
  source: string
  featureCount: number
  coordinateSystem: string
  coordinateSemantic: string
  qualityStatus: QualityStatus
  warnings: string[]
  dataMode: string
  updatedAt: string
  url: string
  isProxy?: boolean
  method?: string
  thresholdMeters?: number
  selectionMethod?: string
  singlePointRankingOnly?: boolean
  provider?: string
  attribution?: string
  basis?: string
  basisLabel?: string
  spacingMeters?: number
  totalWeight?: number
  anchorCount?: number
}

export interface LayerPayload extends LayerMeta {
  geojson: GeoJSONFeatureCollection
}

export interface LayersResponse {
  taskId: string
  status: TaskStatus
  items: LayerMeta[]
  count: number
}

export interface DrawingRequestPayload {
  geometry: GeoJSONGeometry
  coordinateSystem: CoordinateSystem
}
