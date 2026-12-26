/**
 * Deterministic full-stack interaction-quality E2E (no real LLM/AMap network).
 *
 * It drives the real Vue/Pinia UI + real backend AgentSession/Graph/token/task services.
 * The runner (scripts/run-interaction-e2e.mjs) starts isolated backend/Vite processes with
 * LLM/tool-loop disabled and MOCK data mode. Assertions inspect actual Pinia stores,
 * confirmation card DOM, backend session/task/result state and reload recovery.
 */
import { existsSync } from 'node:fs'
import { chromium } from 'playwright-core'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const API_URL = process.env.E2E_API_URL || BASE_URL
const executablePath = process.env.E2E_CHROME_PATH || [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  '/usr/bin/google-chrome',
  '/usr/bin/google-chrome-stable',
  '/usr/bin/chromium-browser',
  '/usr/bin/chromium',
  chromium.executablePath(),
].find((path) => path && existsSync(path))
if (!executablePath) throw new Error('No Chrome/Edge executable; set E2E_CHROME_PATH')
const browser = await chromium.launch({ headless: true, executablePath })
const checks = []
const pageErrors = []
function ok(name, condition, detail = '') {
  checks.push({ name, ok: Boolean(condition) })
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
const LOCATION = { longitude: 114.0576, latitude: 35.301 }
async function rightClickMap(page) {
  const box = await page.locator('.map-root .map-svg').boundingBox()
  if (!box) throw new Error('map svg missing bounds for right-click')
  await page.mouse.click(box.x + box.width * 0.55, box.y + box.height * 0.5, { button: 'right' })
}

async function makePage(sessionSuffix) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  await page.route(/amap\.com|autonavi\.com/, (route) => route.abort())
  await page.addInitScript(({ suffix, location }) => {
    window.__geoInitCalls = 0
    const originalGetPosition = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
    navigator.geolocation.getCurrentPosition = function (success, error, options) {
      window.__geoInitCalls += 1
      return originalGetPosition(success, error, options)
    }
    const sessionId = window.sessionStorage.getItem('cdb_agent_session_v1') || `e2e_quality_${suffix}_${Date.now()}`
    window.sessionStorage.setItem('cdb_agent_session_v1', sessionId)
    window.sessionStorage.setItem('cdb_selected_location_v1', JSON.stringify({
      coordinates: location,
      coordinateSystem: 'WGS84',
      source: 'MAP_POI',
      name: 'E2E 测试中心',
      timestamp: Date.now(),
      accuracy: null,
      placeId: 'e2e_poi_center',
      requestId: 1,
    }))
  }, { suffix: sessionSuffix, location: LOCATION })
  const results = []
  page.on('response', async (res) => {
    if (!res.url().includes('/agent/chat/stream') || res.request().method() !== 'POST') return
    try {
      const text = await res.text()
      for (const block of text.split('\n\n')) {
        const dataLine = block.split('\n').find((line) => line.startsWith('data:'))
        if (!dataLine) continue
        try {
          const event = JSON.parse(dataLine.slice(5).trim())
          if (event.parseSource || event.sessionId) results.push(event)
        } catch { /* ignore keepalive */ }
      }
    } catch { /* ignore closed stream */ }
  })
  await page.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(2600)
  const pinia = async (fn) => page.evaluate((source) => {
    const app = document.querySelector('#app')
    const piniaInstance = app?.__vue_app__?.config?.globalProperties?.$pinia
    if (!piniaInstance) throw new Error('Pinia not available on #app')
    // eslint-disable-next-line no-new-func
    return new Function('pinia', `return (${source})(pinia)`)(piniaInstance)
  }, fn.toString())
  const snapshot = async () => page.evaluate(() => {
    const piniaInstance = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia
    const get = (name) => piniaInstance._s.get(name)
    const agent = get('agent')
    const region = get('region')
    const task = get('task')
    const map = get('map')
    const geo = get('geolocation')
    const plain = (value) => JSON.parse(JSON.stringify(value ?? null))
    return {
      agent: {
        draft: plain(agent.draft),
        token: agent.confirmationToken ?? null,
        canConfirm: Boolean(agent.canConfirm),
        parsing: Boolean(agent.parsing),
        starting: Boolean(agent.starting),
        error: agent.error ?? null,
        draftVersion: agent.draftVersion,
        latestTask: plain(agent.latestTask),
      },
      region: {
        id: region.current?.regionId ?? null,
        name: region.current?.name ?? null,
        radiusMeters: region.current?.radiusMeters ?? null,
        areaSquareMeters: region.current?.areaSquareMeters ?? null,
        geometry: plain(region.current?.geometry ?? null),
        vertexCount: region.current?.vertexCount ?? null,
      },
      task: {
        taskId: task.taskId ?? null,
        status: task.task?.status ?? null,
        result: plain(task.result),
        candidatesCount: plain(task.candidates)?.items?.length ?? null,
        loadingResult: Boolean(task.loadingResult),
        error: task.error ?? null,
        streamState: task.streamState ?? null,
      },
      map: { fitRequest: map.fitRequest },
      geo: {
        source: geo.selectedLocation?.source ?? null,
        name: geo.selectedLocation?.name ?? null,
        position: plain(geo.position),
      },
    }
  })
  await pinia((p) => {
    const store = p._s.get('agent')
    store.dataMode = 'MOCK'
    store.sessionId = window.sessionStorage.getItem('cdb_agent_session_v1')
    return store.sessionId
  }).catch(() => {})
  return { context, page, results, snapshot, pinia }
}

async function send(page, results, text, expectedCount) {
  await page.locator('textarea.prompt-textarea').fill(text)
  await page.locator('[data-testid="send-prompt"]').click()
  for (let i = 0; i < 80; i += 1) {
    await page.waitForTimeout(200)
    if (results.filter((item) => item.parseSource).length > expectedCount) break
  }
  const final = results.filter((item) => item.parseSource).at(-1)
  ok(`response arrived: ${text}`, results.filter((item) => item.parseSource).length > expectedCount, JSON.stringify(results.length))
  await page.waitForTimeout(150)
  return final
}

async function waitTaskDone(page, snapshot) {
  for (let i = 0; i < 120; i += 1) {
    await page.waitForTimeout(250)
    const snap = await snapshot()
    if (snap.task.taskId && snap.task.status === 'COMPLETED' && snap.task.result) return snap
  }
  const finalSnap = await snapshot()
  throw new Error(`task did not complete url=${page.url()} taskState=${JSON.stringify({ taskId: finalSnap.task.taskId, status: finalSnap.task.status, error: finalSnap.task.error, streamState: finalSnap.task.streamState, hasResult: Boolean(finalSnap.task.result) })}`)
}

async function backendTask(taskId) {
  const task = await (await fetch(`${API_URL}/api/v1/tasks/${taskId}`)).json()
  const result = await (await fetch(`${API_URL}/api/v1/tasks/${taskId}/result`)).json()
  const candidates = await (await fetch(`${API_URL}/api/v1/tasks/${taskId}/candidates`)).json()
  return { task: task.data, result: result.data, candidates: candidates.data }
}

// ---------------------------------------------------------------------------
// Scenario D/E/state consistency/full chain: location context -> draft -> edits ->
// token rotation -> real map polygon -> confirm -> task -> result -> reload.
const main = await makePage('chain')
ok('entry requests location permission even when a MAP_POI selected context is restored', (await main.page.evaluate(() => window.__geoInitCalls)) === 1, String(await main.page.evaluate(() => window.__geoInitCalls)))
let snap = await main.snapshot()
ok('seeded selected context is MAP_POI / WGS84 and geolocation position is not forged', snap.geo.source === 'MAP_POI' && snap.geo.name === 'E2E 测试中心' && snap.geo.position === null)
const first = await send(main.page, main.results, '分析当前位置2km内药店', 0)
snap = await main.snapshot()
const firstDraft = snap.agent.draft
ok('draft created from selected MAP_POI context (2km buffer, real polygon)', first.parseSource === 'RULE' && first.canConfirm === true && snap.agent.canConfirm && firstDraft.regionResolved.radiusMeters === 2000 && firstDraft.regionResolved.locationSource === 'MAP_POI' && snap.region.id === firstDraft.regionId && snap.region.vertexCount > 16 && snap.region.areaSquareMeters > 12_000_000)
const token0 = snap.agent.token
ok('server token and displayed draft exist; no task created by parsing', Boolean(token0) && first.taskCreated == null && snap.task.taskId == null && snap.agent.canConfirm)
const firstCardText = await main.page.locator('[data-testid="region-confirm-card"]').innerText()
ok('pre-analysis card hides internal AUTO budget/recommendation wording; only region/range and explicit params shown', !firstCardText.includes('初始优化预算') && !firstCardText.includes('推荐新增') && !firstCardText.includes('AUTO') && !firstCardText.includes('非最终推荐') && (await main.page.locator('[data-testid="confirm-param-newFacilityCount"]').count()) === 0)
const firstGeometry = JSON.stringify(snap.region.geometry)
const firstArea = snap.region.areaSquareMeters
const firstFit = snap.map.fitRequest

// Race guard: while a newer edit is in-flight, the old confirmation card cannot confirm.
let released
const gate = new Promise((resolve) => { released = resolve })
let reached
const editStarted = new Promise((resolve) => { reached = resolve })
let held = false
await main.page.route('**/api/v1/agent/chat/stream', async (route) => {
  let message = ''
  try { message = JSON.parse(route.request().postData() || '{}').message || '' } catch { /* ignore */ }
  if (message === '3000米' && !held) {
    held = true
    reached()
    await gate
  }
  const response = await route.fetch()
  await route.fulfill({ response })
})
await main.page.locator('textarea.prompt-textarea').fill('3000米')
await main.page.locator('[data-testid="send-prompt"]').click()
await editStarted
await main.page.waitForTimeout(200)
snap = await main.snapshot()
ok('while newer edit is parsing, old confirmation card is frozen', snap.agent.parsing === true && snap.agent.canConfirm === false && await main.page.locator('[data-testid="confirm-start"]').isDisabled())
const blockedConfirm = await main.page.evaluate(async () => {
  const p = document.querySelector('#app').__vue_app__.config.globalProperties.$pinia
  return await p._s.get('agent').startAnalysis()
})
snap = await main.snapshot()
ok('confirm action during parsing is rejected without consuming old token/task', blockedConfirm === null && snap.agent.token === token0 && snap.task.taskId == null && main.results.filter((item) => item.parseSource).length === 1)
released()
for (let i = 0; i < 80 && main.results.filter((item) => item.parseSource).length < 2; i += 1) await main.page.waitForTimeout(200)
await main.page.unroute('**/api/v1/agent/chat/stream')
await main.page.waitForTimeout(250)
snap = await main.snapshot()
ok('delayed 3000米 response updates draft, polygon, token after release', snap.agent.draft.regionResolved.radiusMeters === 3000 && snap.region.radiusMeters === 3000 && snap.agent.token !== token0 && snap.agent.canConfirm)
const token3000 = snap.agent.token
const region3000 = snap.region.id

const radiusEdit = await send(main.page, main.results, '1km吧', 2)
snap = await main.snapshot()
const radius1000 = snap.region.id
const radiusDebug = {
  parse: radiusEdit.parseSource, task: Boolean(radiusEdit.taskCreated), draftRadius: snap.agent.draft?.regionResolved?.radiusMeters,
  regionRadius: snap.region.radiusMeters, regionId: snap.region.id, oldRegion: region3000, area: snap.region.areaSquareMeters,
  firstArea, name: snap.region.name, tokenChanged: snap.agent.token !== token3000, fit: snap.map.fitRequest, firstFit,
  source: snap.agent.draft?.regionResolved?.locationSource,
}
ok('1km吧 re-buffers polygon+area at 1000m, keeps threshold/center/MAP_POI, rotates token', radiusEdit.parseSource === 'DRAFT_UPDATE' && radiusEdit.taskCreated == null && snap.agent.draft.regionResolved.radiusMeters === 1000 && snap.region.radiusMeters === 1000 && snap.region.id !== region3000 && JSON.stringify(snap.region.geometry) !== firstGeometry && snap.region.areaSquareMeters / firstArea > 0.24 && snap.region.areaSquareMeters / firstArea < 0.26 && snap.region.name.includes('E2E 测试中心') && snap.agent.token !== token3000 && snap.map.fitRequest > firstFit && snap.agent.draft.regionResolved.locationSource === 'MAP_POI', JSON.stringify(radiusDebug))
ok('map store shows the new polygon while confirmation card is live-updated', (await main.page.locator('[data-testid="region-confirm-card"]').innerText()).includes('1000 米') && snap.region.areaSquareMeters === snap.agent.draft.regionResolved.areaSquareMeters)

const countEdit = await send(main.page, main.results, '数量2', 3)
snap = await main.snapshot()
const token2 = snap.agent.token
ok('数量2 updates only count, polygon unchanged, token rotates, no task', countEdit.parseSource === 'DRAFT_UPDATE' && snap.agent.draft.parameters.newFacilityCount.effectiveValue === 2 && snap.agent.draft.parameters.newFacilityCount.source === 'LLM_PARSED' && snap.region.id === radius1000 && snap.region.areaSquareMeters === firstArea / 4 || (snap.region.id === radius1000 && Math.abs(snap.region.areaSquareMeters / firstArea - 0.25) < 0.003) && snap.agent.token !== token3000 && snap.task.taskId == null)
ok('confirmation card displays updated count', (await main.page.locator('[data-testid="confirm-param-newFacilityCount"]').innerText()).includes('2'))

const thresholdEdit = await send(main.page, main.results, '服务半径改成1000米', 4)
snap = await main.snapshot()
const latestToken = snap.agent.token
ok('service threshold edit changes threshold only (no polygon change), rotates token, no task', thresholdEdit.parseSource === 'DRAFT_UPDATE' && snap.agent.draft.parameters.serviceThresholdMeters.effectiveValue === 1000 && snap.agent.draft.parameters.serviceThresholdMeters.source === 'LLM_PARSED' && snap.region.id === radius1000 && Math.abs(snap.region.areaSquareMeters / firstArea - 0.25) < 0.003 && snap.agent.token !== token2 && snap.task.taskId == null)
ok('card displays latest threshold and draft version', (await main.page.locator('[data-testid="confirm-param-serviceThresholdMeters"]').innerText()).includes('1000') && Number(await main.page.locator('[data-testid="region-confirm-card"]').getAttribute('data-draft-version')) === snap.agent.draftVersion)
// Old token from before parameter/range edits is rejected by real backend; no extra task is created.
const staleTokenResponse = await main.page.evaluate(async ({ sid, token }) => {
  const res = await fetch('/api/v1/agent/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sessionId: sid, confirm: true, confirmationToken: token, dataMode: 'MOCK' }) })
  return (await res.json()).data
}, { sid: await main.pinia((p) => p._s.get('agent').sessionId), token: token3000 })
ok('old confirmation token is rejected by real backend after edits', staleTokenResponse.taskCreated == null && staleTokenResponse.supported === false && staleTokenResponse.uiEvents.some((event) => event.type === 'error_card' && String(event.data?.code || '').startsWith('CONFIRMATION_')))
// Old token rejection did not consume the fresh token (invalid token vs wrong token order: token3000 is invalid, fresh pending remains).
snap = await main.snapshot()
ok('fresh token still ready after stale-token rejection', snap.agent.token === latestToken && snap.agent.canConfirm === true)

await main.page.locator('[data-testid="confirm-start"]').click()
for (let i = 0; i < 120; i += 1) {
  await main.page.waitForTimeout(250)
  snap = await main.snapshot()
  if (snap.task.taskId) break
}
const taskId = snap.task.taskId
ok('UI confirmation creates a real task from latest draft', Boolean(taskId) && main.page.url().includes(`/tasks/${taskId}`))
snap = await waitTaskDone(main.page, main.snapshot)
const backend = await backendTask(taskId)
ok('task completes and frontend taskStore receives result', backend.task.status === 'COMPLETED' && snap.task.status === 'COMPLETED' && snap.task.result != null && backend.result != null)
ok('only the live task-progress card remains; duplicate static task card and dead 查看任务进度 link are gone', (await main.page.locator('.task-progress').count()) === 1 && (await main.page.locator('[data-testid="agent-task-card"]').count()) === 0 && !(await main.page.locator('.chat-list').innerText()).includes('查看任务进度') && !(await main.page.locator('.chat-list').innerText()).includes('Registry 工具计划'))
ok('created task uses latest edited parameters and edited polygon region', backend.task.parameters.newFacilityCount.effectiveValue === 2 && backend.task.parameters.serviceThresholdMeters.effectiveValue === 1000 && backend.task.regionId === radius1000 && backend.result.parameters.newFacilityCount.effectiveValue === 2 && backend.result.parameters.serviceThresholdMeters.effectiveValue === 1000)
const countDebug = {
  taskParam: backend.task.parameters.newFacilityCount, pool: backend.candidates.items.length,
  candSelectedIds: backend.candidates.selectedCandidateIds, candSelectedCount: backend.candidates.selectedCount,
  candSelectedFacilityCount: backend.candidates.selectedFacilityCount, resultSelectedIds: backend.result.selectedCandidateIds,
  resultSelectedFacilityCount: backend.result.selectedFacilityCount, optK: backend.result.optimization.k,
  optSelectedCount: backend.result.optimization.selectedCount, optSelectedIds: backend.result.optimization.selectedCandidateIds,
  resultCandidateCount: backend.result.candidateCount, candCandidateCount: backend.candidates.candidateCount,
  suggested: backend.result.suggestedFacilityCount, suggestedSource: backend.result.suggestedFacilityCountSource,
  requested: backend.candidates.requestedFacilityCount,
}
ok('requested budget, candidate pool, MCLP outcome and business suggestion are reconciled (no contradictory selected/suggested counts)', backend.task.parameters.newFacilityCount.effectiveValue === 2 && backend.candidates.requestedFacilityCount === 2 && backend.result.optimization.requestedFacilityCount === 2 && backend.candidates.items.length >= 2 && backend.candidates.selectedCandidateIds.length === 0 && backend.candidates.selectedCount === 0 && backend.candidates.selectedFacilityCount === 0 && backend.result.selectedCandidateIds.length === 0 && backend.result.selectedFacilityCount === 0 && backend.candidates.selectionShortfall === 2 && backend.result.optimization.k === 2 && backend.result.optimization.selectedCount === 0 && backend.result.candidateCount === backend.candidates.items.length && backend.candidates.candidateCount === backend.candidates.items.length && backend.result.suggestedFacilityCount === 0 && backend.candidates.suggestedFacilityCount === 0 && backend.result.suggestedFacilityCountSource === 'RECONCILED_NO_SELECTED_FACILITY' && JSON.stringify(backend.candidates.selectedCandidateIds) === JSON.stringify(backend.result.selectedCandidateIds) && JSON.stringify(backend.result.optimization.selectedCandidateIds) === JSON.stringify(backend.result.selectedCandidateIds) && backend.result.summary.includes('业务建议新增数量为 0 家') && backend.result.summary.includes(`候选点池 ${backend.candidates.items.length} 个`) && backend.result.summary.includes('实际选中0个'), JSON.stringify(countDebug))
ok('frontend result/candidates reflect backend task result', Array.isArray(snap.task.result.metrics?.coverage ? [snap.task.result.metrics.coverage] : []) && snap.task.result.metrics.coverage.areaCoverageRatio >= 0 && snap.task.candidatesCount === (backend.candidates.items?.length ?? 0))

await main.page.reload({ waitUntil: 'domcontentloaded' })
for (let i = 0; i < 80; i += 1) {
  await main.page.waitForTimeout(250)
  snap = await main.snapshot()
  if (snap.task.taskId && snap.task.status === 'COMPLETED' && snap.task.result) break
}
ok('task page reload restores task/result from backend without stale state', snap.task.taskId === taskId && snap.task.status === 'COMPLETED' && snap.task.result != null && snap.task.candidatesCount === (backend.candidates.items?.length ?? 0))
await rightClickMap(main.page)
await main.page.locator('[data-testid="map-context-menu"]').waitFor()
ok('right-click after completed analysis opens 取消 menu and keeps the result until clicked', (await main.page.locator('[data-testid="map-cancel-action"]').innerText()).trim() === '取消' && (await main.snapshot()).task.taskId === taskId)
await main.page.locator('[data-testid="map-cancel-action"]').click()
for (let i = 0; i < 40; i += 1) {
  await main.page.waitForTimeout(100)
  snap = await main.snapshot()
  if (!snap.task.taskId && !snap.region.id && !snap.agent.draft) break
}
ok('clicking 取消 after completed analysis clears the old result and returns to workspace', !main.page.url().includes(`/tasks/${taskId}`) && snap.task.taskId === null && snap.task.result === null && snap.agent.draft === null && snap.region.id === null && (await main.page.locator('.task-progress').count()) === 0 && !(await main.page.locator('.map-root').getAttribute('data-rendered-layers') || '').split(',').includes('candidates') && (await main.page.locator('.poly-region').count()) === 0 && (await main.page.locator('.map-empty').count()) === 0 && !(await main.page.locator('.map-root').innerText()).includes('选择或绘制一个分析区域'), JSON.stringify({ url: main.page.url(), taskId: snap.task.taskId, regionId: snap.region.id, draft: Boolean(snap.agent.draft) }))
await main.page.locator('[data-testid="open-task-history"]').click()
await main.page.locator('[data-testid="task-history-panel"]').waitFor()
const historyRow = main.page.locator(`[data-testid="history-item-${taskId}"]`)
await historyRow.waitFor({ timeout: 8000 })
ok('历史分析 lists the previous analysis with result summary and reopen affordance', (await historyRow.innerText()).includes(taskId) && (await historyRow.innerText()).includes('已完成') && (await historyRow.innerText()).includes('重新查看分析结果') && (await main.page.locator('[data-testid="task-history-panel"] .history-item').count()) >= 1)
await historyRow.click()
for (let i = 0; i < 80; i += 1) {
  await main.page.waitForTimeout(150)
  snap = await main.snapshot()
  if (snap.task.taskId === taskId && snap.task.status === 'COMPLETED' && snap.task.result) break
}
ok('history reopens the completed analysis and restores its region/result on the map', main.page.url().includes(`/tasks/${taskId}`) && snap.task.taskId === taskId && snap.task.result != null && snap.region.id === radius1000 && (await main.page.locator('[data-testid="task-history-panel"]').count()) === 0 && (await main.page.locator('.result-panel .rp-title').innerText()).length > 0)

// ---------------------------------------------------------------------------
// Clarification card must round-trip to backend (server validation + fresh token).
const clarify = await makePage('clarify')
const clarifyFirst = await send(clarify.page, clarify.results, '分析当前位置2km内药店，服务半径 10 米', 0)
snap = await clarify.snapshot()
ok('invalid explicit threshold produces clarification with no token', clarifyFirst.needsClarification === true && clarifyFirst.canConfirm === false && snap.agent.token === null && snap.agent.draft.clarifications.some((field) => field.parameterName === 'serviceThresholdMeters'))
ok('clarification card visible and confirm disabled', await clarify.page.locator('[data-testid="agent-clarify-card"]').isVisible() && await clarify.page.locator('[data-testid="confirm-start"]').isDisabled())
await clarify.page.locator('[data-testid="clarify-input-serviceThresholdMeters"]').fill('800')
await clarify.page.locator('[data-testid="clarify-submit-serviceThresholdMeters"]').click()
for (let i = 0; i < 80 && clarify.results.filter((item) => item.parseSource).length < 2; i += 1) await clarify.page.waitForTimeout(200)
await clarify.page.waitForTimeout(250)
snap = await clarify.snapshot()
ok('clarification submit round-trips through backend and issues fresh valid token', clarify.results.filter((item) => item.parseSource).length >= 2 && clarify.results.filter((item) => item.parseSource).at(-1).parseSource === 'DRAFT_UPDATE' && snap.agent.draft.parameters.serviceThresholdMeters.effectiveValue === 800 && snap.agent.token && snap.agent.canConfirm && snap.agent.draft.clarifications.length === 0)
ok('clarification card disappears and old local-only stuck state is gone', await clarify.page.locator('[data-testid="agent-clarify-card"]').count() === 0 && await clarify.page.locator('[data-testid="confirm-start"]').isEnabled())
const clarifyToken = snap.agent.token
await clarify.page.locator('[data-testid="confirm-start"]').click()
for (let i = 0; i < 120; i += 1) {
  await clarify.page.waitForTimeout(250)
  snap = await clarify.snapshot()
  if (snap.task.taskId) break
}
const clarifyTaskId = snap.task.taskId
const clarifyBackend = await backendTask(clarifyTaskId)
ok('clarification-resolved draft confirms once with server-validated value', Boolean(clarifyTaskId) && clarifyTaskId !== taskId && clarifyBackend.task.status === 'COMPLETED' && clarifyBackend.task.parameters.serviceThresholdMeters.effectiveValue === 800 && Boolean(clarifyToken))

await main.context.close()
await clarify.context.close()

// ---------------------------------------------------------------------------
// Map initial/refresh location behavior (Vector fallback, deterministic offline):
// 1) permission denied → request once, stop loading, show Beijing default without fake GPS;
// 2) permission granted → show the real browser location and no default fallback hint.
const deniedContext = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const deniedPage = await deniedContext.newPage()
deniedPage.on('pageerror', (error) => pageErrors.push(String(error)))
await deniedPage.route(/amap\.com|autonavi\.com/, (route) => route.abort())
await deniedPage.addInitScript(() => {
  window.__geoInitCalls = Number(window.sessionStorage.getItem('__geoInitCallCount') || 0)
  navigator.geolocation.getCurrentPosition = function (_success, error) {
    window.__geoInitCalls += 1
    window.sessionStorage.setItem('__geoInitCallCount', String(window.__geoInitCalls))
    setTimeout(() => error?.({ code: 1, message: 'User denied Geolocation' }), 400)
  }
})
await deniedPage.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
await deniedPage.locator('[data-testid="map-initial-loading"]').waitFor({ timeout: 8000 })
const initialOverlay = deniedPage.locator('[data-testid="map-initial-loading"]')
const initialOverlayStyle = await initialOverlay.evaluate((el) => {
  const style = getComputedStyle(el)
  return { background: style.backgroundColor, zIndex: style.zIndex, position: style.position }
})
const deniedRoot = deniedPage.locator('.map-root')
ok('while loading/requesting location the map is covered by an opaque map-free loading panel', await initialOverlay.isVisible() && initialOverlayStyle.position === 'absolute' && initialOverlayStyle.background !== 'rgba(0, 0, 0, 0)' && initialOverlayStyle.background !== 'transparent' && Number(initialOverlayStyle.zIndex) >= 100 && (await deniedPage.locator('[data-testid="map-default-location"]').count()) === 0 && (await deniedRoot.getAttribute('data-default-location')) === '')
await deniedPage.locator('[data-testid="map-default-location"]').waitFor({ timeout: 8000 })
ok('initial/refresh asks browser location permission; denied request finishes without endless spinner', (await deniedPage.evaluate(() => window.__geoInitCalls)) === 1 && (await deniedPage.locator('.map-loading').count()) === 0 && (await deniedPage.locator('[data-testid="map-initial-loading"]').count()) === 0)
ok('denied permission falls back to visible Beijing default map, not an unknown empty map', (await deniedRoot.getAttribute('data-default-location')) === 'beijing' && (await deniedPage.locator('[data-testid="map-default-location"]').innerText()).includes('北京') && (await deniedPage.locator('.map-empty').count()) === 0 && !(await deniedRoot.innerText()).includes('选择或绘制一个分析区域'))
ok('denied permission never fabricates GPS marker/source', (await deniedRoot.getAttribute('data-geolocated')) === 'false' && (await deniedPage.locator('.user-location').count()) === 0 && (await deniedPage.locator('[data-testid="selected-location-status"]').count()) === 0)
await deniedPage.reload({ waitUntil: 'domcontentloaded' })
await deniedPage.locator('[data-testid="map-default-location"]').waitFor({ timeout: 8000 })
ok('refresh requests location permission again and denied fallback still settles on Beijing', (await deniedPage.evaluate(() => window.__geoInitCalls)) === 2 && (await deniedRoot.getAttribute('data-default-location')) === 'beijing' && (await deniedPage.locator('[data-testid="map-initial-loading"]').count()) === 0)
await deniedPage.locator('.map-toolbar .tool-btn', { hasText: '矩形' }).click()
ok('rectangle drawing has no extra toolbar cancel button and says right-click cancels', (await deniedPage.locator('.map-root.draw-rectangle').count()) === 1 && (await deniedPage.locator('.map-toolbar button', { hasText: '取消' }).count()) === 0 && (await deniedPage.locator('.map-toolbar').innerText()).includes('右键取消绘制'))
await rightClickMap(deniedPage)
await deniedPage.locator('[data-testid="map-context-menu"]').waitFor()
ok('right-click rectangle drawing opens a 取消 menu without cancelling immediately', (await deniedPage.locator('.map-root.draw-rectangle').count()) === 1 && (await deniedPage.locator('[data-testid="map-cancel-action"]').innerText()).trim() === '取消')
await deniedPage.locator('[data-testid="map-cancel-action"]').click()
ok('clicking 取消 cancels rectangle drawing and returns to browse', (await deniedPage.locator('.map-root.draw-browse').count()) === 1 && (await deniedPage.locator('[data-testid="map-context-menu"]').count()) === 0)
await deniedPage.locator('.map-toolbar .tool-btn', { hasText: '多边形' }).click()
ok('polygon drawing also has no toolbar cancel button', (await deniedPage.locator('.map-root.draw-polygon').count()) === 1 && (await deniedPage.locator('.map-toolbar button', { hasText: '取消' }).count()) === 0)
await rightClickMap(deniedPage)
await deniedPage.locator('[data-testid="map-context-menu"]').waitFor()
ok('right-click polygon drawing opens a 取消 menu and waits for click', (await deniedPage.locator('.map-root.draw-polygon').count()) === 1 && (await deniedPage.locator('[data-testid="map-context-menu"]').count()) === 1)
await deniedPage.locator('[data-testid="map-cancel-action"]').click()
ok('clicking 取消 cancels polygon drawing and returns to browse', (await deniedPage.locator('.map-root.draw-browse').count()) === 1)

// Redraw regression: the second rectangle must replace the old draft region. Previously
// "使用当前选中的区域" kept resolving the first draft region.
async function drawRectangle(page, x1, y1, x2, y2) {
  const svg = page.locator('.map-root .map-svg')
  const box = await svg.boundingBox()
  if (!box) throw new Error('map svg missing bounds for rectangle redraw test')
  await page.locator('.map-toolbar .tool-btn', { hasText: '矩形' }).click()
  await page.locator('.map-root.draw-rectangle').waitFor()
  await page.mouse.move(box.x + box.width * x1, box.y + box.height * y1)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * x2, box.y + box.height * y2, { steps: 5 })
  await page.mouse.up()
}
const readPinia = async (page, source) => page.evaluate((fnSource) => {
  const p = document.querySelector('#app')?.__vue_app__?.config?.globalProperties?.$pinia
  // eslint-disable-next-line no-new-func
  return new Function('pinia', `return (${fnSource})(pinia)`)(p)
}, source.toString())
const regionAndDraftId = (page) => readPinia(page, (pinia) => ({
  regionId: pinia._s.get('region').current?.regionId ?? null,
  draftId: pinia._s.get('agent').draft?.regionId ?? null,
  pendingId: pinia._s.get('agent').pendingDrawingRegion?.regionId ?? null,
  taskId: pinia._s.get('task').taskId ?? null,
  area: pinia._s.get('region').current?.areaSquareMeters ?? null,
}))
await drawRectangle(deniedPage, 0.35, 0.32, 0.47, 0.44)
let redrawState = null
for (let i = 0; i < 80; i += 1) {
  await deniedPage.waitForTimeout(100)
  redrawState = await regionAndDraftId(deniedPage)
  if (redrawState.regionId && redrawState.pendingId === redrawState.regionId) break
}
ok('drawing a rectangle only creates a pending region; no draft, LLM analysis or task starts automatically', Boolean(redrawState?.regionId) && redrawState.pendingId === redrawState.regionId && redrawState.draftId === null && redrawState.taskId === null && (await deniedPage.locator('[data-testid="pending-drawing-card"]').count()) === 1 && (await deniedPage.locator('[data-testid="confirm-drawn-region"]').isEnabled()), JSON.stringify(redrawState))
const firstDrawnRegionId = redrawState.regionId
const firstDrawnArea = redrawState.area
await drawRectangle(deniedPage, 0.55, 0.55, 0.7, 0.7)
let secondRedraw = null
for (let i = 0; i < 80; i += 1) {
  await deniedPage.waitForTimeout(100)
  secondRedraw = await regionAndDraftId(deniedPage)
  if (secondRedraw.regionId && secondRedraw.regionId !== firstDrawnRegionId && secondRedraw.pendingId === secondRedraw.regionId) break
}
ok('redrawing replaces the pending rectangle without starting analysis', Boolean(secondRedraw?.regionId) && secondRedraw.regionId !== firstDrawnRegionId && secondRedraw.area !== firstDrawnArea && secondRedraw.pendingId === secondRedraw.regionId && secondRedraw.draftId === null && secondRedraw.taskId === null, JSON.stringify({ firstDrawnRegionId, firstDrawnArea, secondRedraw }))
await rightClickMap(deniedPage)
await deniedPage.locator('[data-testid="map-context-menu"]').waitFor()
ok('right-click after drawing shows 取消 while keeping the region until confirmed', (await deniedRoot.innerText()).includes('取消') && (await regionAndDraftId(deniedPage)).regionId === secondRedraw.regionId)
await deniedPage.locator('[data-testid="map-cancel-action"]').click()
await deniedPage.waitForTimeout(250)
const clearedRedrawState = await regionAndDraftId(deniedPage)
ok('clicking 取消 clears the drawn region without bringing back the removed empty-state panel', clearedRedrawState.regionId === null && clearedRedrawState.draftId === null && clearedRedrawState.pendingId === null && clearedRedrawState.taskId === null && (await deniedPage.locator('.map-empty').count()) === 0 && !(await deniedRoot.innerText()).includes('选择或绘制一个分析区域'))
await deniedPage.locator('.map-toolbar .tool-btn', { hasText: '矩形' }).click()
const tinyBox = await deniedPage.locator('.map-root .map-svg').boundingBox()
if (!tinyBox) throw new Error('map svg missing bounds for tiny rectangle test')
await deniedPage.mouse.click(tinyBox.x + tinyBox.width * 0.5, tinyBox.y + tinyBox.height * 0.5)
await deniedPage.locator('[data-testid="draw-notice"]').waitFor()
ok('single click / zero-area rectangle is rejected locally with a friendly hint, not an INVALID_GEOMETRY API error', (await deniedPage.locator('[data-testid="draw-notice"]').innerText()).includes('太小') && (await deniedPage.locator('.map-root.draw-rectangle').count()) === 1 && (await regionAndDraftId(deniedPage)).regionId === null && !(await deniedPage.locator('.chat-list').innerText()).includes('几何无效'))
await rightClickMap(deniedPage)
await deniedPage.locator('[data-testid="map-cancel-action"]').click()
ok('right-click menu still cancels an invalid rectangle drawing attempt', (await deniedPage.locator('.map-root.draw-browse').count()) === 1)
await drawRectangle(deniedPage, 0.4, 0.42, 0.56, 0.58)
let confirmableState = null
for (let i = 0; i < 80; i += 1) {
  await deniedPage.waitForTimeout(100)
  confirmableState = await regionAndDraftId(deniedPage)
  if (confirmableState.regionId && confirmableState.pendingId === confirmableState.regionId) break
}
ok('the pending drawn region waits for explicit confirmation before analysis', Boolean(confirmableState?.regionId) && confirmableState.taskId === null && confirmableState.draftId === null && (await deniedPage.locator('[data-testid="confirm-drawn-region"]').isVisible()))
await deniedPage.locator('[data-testid="confirm-drawn-region"]').click()
let confirmedDrawState = null
for (let i = 0; i < 160; i += 1) {
  await deniedPage.waitForTimeout(100)
  confirmedDrawState = await regionAndDraftId(deniedPage)
  if (confirmedDrawState.taskId) break
}
ok('clicking 确认区域并开始分析 is the point where the drawn region starts a task', Boolean(confirmedDrawState?.taskId) && confirmedDrawState.regionId === confirmableState.regionId && confirmedDrawState.draftId === confirmableState.regionId && deniedPage.url().includes(`/tasks/${confirmedDrawState.taskId}`), JSON.stringify({ confirmableState, confirmedDrawState, url: deniedPage.url() }))
await deniedContext.close()

const grantedContext = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: { longitude: 116.401, latitude: 39.91, accuracy: 18 }, permissions: ['geolocation'] })
const grantedPage = await grantedContext.newPage()
grantedPage.on('pageerror', (error) => pageErrors.push(String(error)))
await grantedPage.route(/amap\.com|autonavi\.com/, (route) => route.abort())
await grantedPage.addInitScript(() => {
  window.__geoInitCalls = 0
  const original = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
  navigator.geolocation.getCurrentPosition = function (success, error, options) {
    window.__geoInitCalls += 1
    return original(success, error, options)
  }
})
await grantedPage.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
await grantedPage.locator('.user-location').waitFor({ timeout: 8000 })
ok('granted permission shows real browser location marker and stops loading', (await grantedPage.evaluate(() => window.__geoInitCalls)) === 1 && (await grantedPage.locator('.user-location').count()) === 1 && (await grantedPage.locator('.map-loading').count()) === 0)
ok('granted permission keeps real BROWSER_GPS context and does not show Beijing fallback hint', (await grantedPage.locator('.map-root').getAttribute('data-default-location')) === '' && (await grantedPage.locator('[data-testid="map-default-location"]').count()) === 0 && (await grantedPage.locator('.map-root').getAttribute('data-geolocated')) === 'true' && (await grantedPage.locator('[data-testid="selected-location-status"]').innerText()).includes('浏览器定位'))
await grantedContext.close()

await browser.close()
ok('no page errors', pageErrors.length === 0, JSON.stringify(pageErrors))
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter((item) => item.ok).length, pageErrors, mainTaskId: taskId, clarifyTaskId }, null, 2))
