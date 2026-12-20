/**
 * Phase 7 reproducible browser acceptance (requires running backend + Vite dev server):
 *   cd frontend && npm run dev
 *   cd frontend && npm run test:e2e
 *
 * Uses existing playwright-core + a local Chrome/Edge; no new dependency. The script aborts
 * AMap JS requests so the deterministic built-in VectorMapCanvas is exercised for drawing,
 * layer toggles and candidate marker clicks. The AMap engine itself is still covered by the
 * separate manual/browser smoke with real AMap (see Phase 6/7 report).
 */
import { existsSync } from 'node:fs'

import { chromium } from 'playwright-core'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const executablePath =
  process.env.E2E_CHROME_PATH ||
  ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find((p) => {
    return existsSync(p)
  })
if (!executablePath) throw new Error('No Chrome/Edge executable; set E2E_CHROME_PATH')

const browser = await chromium.launch({ headless: true, executablePath })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
const pageErrors = []
page.on('pageerror', (err) => pageErrors.push(String(err)))
await page.route(/amap\.com|autonavi\.com/, (route) => route.abort())
const checks = []
function ok(name, condition, detail = '') {
  checks.push({ name, ok: Boolean(condition), detail })
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
async function waitRegion(text) {
  await page.locator('.station-region').filter({ hasText: text }).waitFor({ timeout: 30000 })
}

await page.goto(BASE_URL, { waitUntil: 'networkidle' })
await page.locator('.map-root').waitFor({ timeout: 15000 })
ok('initial station layout', await page.locator('.station-bar').isVisible() && (await page.locator('.map-root').count()) === 1)
ok('vector fallback engine loads', await page.locator('.map-root .map-svg').isVisible())
ok('map search control exists', await page.locator('.location-search input').isVisible())

// Independent administrative search
await page.locator('.location-search input').fill('深圳市南山区')
await page.locator('.location-search button[type="submit"]').click()
await waitRegion('南山')
ok('administrative search sets current region', (await page.locator('.station-region').innerText()).includes('南山'))

// Independent address + radius search
await page.locator('.location-search input').fill('深圳大学附近 1 公里')
await page.locator('.location-search button[type="submit"]').click()
await waitRegion('深圳大学')
ok('address search sets current region', (await page.locator('.station-region').innerText()).includes('深圳大学'))

// Drawing: rectangle + cancel + polygon
const svg = page.locator('.map-root .map-svg')
const box = await svg.boundingBox()
if (!box) throw new Error('map svg missing bounds')
await page.locator('.map-toolbar .tool-btn', { hasText: '矩形' }).click()
await svg.dispatchEvent('pointerdown', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: box.x + box.width * 0.42, clientY: box.y + box.height * 0.36 })
await svg.dispatchEvent('pointermove', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: box.x + box.width * 0.56, clientY: box.y + box.height * 0.52 })
await svg.dispatchEvent('pointerup', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: box.x + box.width * 0.56, clientY: box.y + box.height * 0.52 })
await page.waitForTimeout(2500)
ok('rectangle drawing updates region', !(await page.locator('.station-region').innerText()).includes('未选择'))
await page.locator('.map-toolbar .tool-btn', { hasText: '多边形' }).click()
await page.locator('.map-root.draw-polygon').waitFor()
await page.locator('.map-toolbar button', { hasText: '取消' }).first().click()
ok('cancel drawing returns to browse', await page.locator('.map-root.draw-browse').count() === 1)
await page.locator('.map-toolbar .tool-btn', { hasText: '多边形' }).click()
for (const [x, y] of [
  [0.43, 0.36],
  [0.57, 0.36],
  [0.5, 0.52],
]) {
  await svg.dispatchEvent('pointerdown', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: box.x + box.width * x, clientY: box.y + box.height * y })
  await svg.dispatchEvent('pointerup', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: box.x + box.width * x, clientY: box.y + box.height * y })
}
await page.getByRole('button', { name: /完成绘制/ }).click()
await page.waitForTimeout(2500)
ok('polygon drawing finishes', await page.locator('.map-root.draw-browse').count() === 1)

// Prompt + confirmation -> real task
await page.locator('textarea.prompt-textarea').fill('分析当前区域药店覆盖，推荐 2 家，服务半径 800 米')
await page.locator('[data-testid="send-prompt"]').click()
await page.locator('[data-testid="confirm-start"]').waitFor({ timeout: 25000 })
ok('ordinary message prepares draft without task', (await page.locator('.chat-list').innerText()).includes('确认'))
await page.locator('[data-testid="confirm-start"]').click()
await page.locator('.result-panel .rp-tabs').waitFor({ timeout: 60000 })
await page.waitForTimeout(1200)
ok('confirmed task result displayed', (await page.locator('.result-panel .rp-title').innerText()).length > 0)
const resultTaskId = page.url().split('/tasks/')[1]
const resultData = await page.evaluate(async (id) => (await (await fetch(`/api/v1/tasks/${id}/result`)).json()).data, resultTaskId)
ok('primary optimization mode is explicit', resultData?.optimization?.analysisMode === 'WALKING_NETWORK' || resultData?.optimization?.analysisMode === 'EUCLIDEAN_FALLBACK', JSON.stringify({ mode: resultData?.optimization?.analysisMode }))
const walkingMode = resultData?.optimization?.analysisMode === 'WALKING_NETWORK'
if (walkingMode) {
  ok('walking primary exposes snap/coverage/travel evidence', resultData?.metrics?.walkingAccessibility?.available === true && Number.isFinite(resultData.metrics.walkingAccessibility.baselineNetworkCoverageRatio) && Boolean(resultData.metrics.walkingAccessibility.selectedEvaluation))
  ok('walking UI summary and blind-spot layer are shown', (await page.locator('.result-panel').innerText()).includes('真实步行路网多目标评价') && (await page.locator('.layer-control').innerText()).includes('步行路网服务盲区'))
} else {
  ok('Euclidean fallback is explicitly disclosed', String(resultData?.metrics?.walkingAccessibility?.warnings || []).includes('降级') || JSON.stringify(resultData?.limitations || []).includes('降级'))
}

// Layer toggle really changes rendered layer hook
const rendered = async () => await page.locator('.map-root').getAttribute('data-rendered-layers') || ''
const before = await rendered()
ok('map has result layers', before.split(',').includes('candidates'))
const facilityLabel = page.locator('.layer-control .lc-row', { hasText: '现有药店 POI' })
const checkbox = facilityLabel.locator('input[type="checkbox"]')
await checkbox.click()
await page.waitForTimeout(300)
ok('layer toggle off removes map layer', !(await rendered()).split(',').includes('facilities'))
await checkbox.click()
await page.waitForTimeout(300)
ok('layer toggle on restores map layer', (await rendered()).split(',').includes('facilities'))

// Map candidate marker click -> selected detail
await page.getByRole('button', { name: /^候选点/ }).click()
await page.waitForTimeout(300)
const marker = page.locator('.pt-candidate.picked').first()
ok('candidate marker exists', (await marker.count()) > 0)
await marker.click()
await page.locator('.candidate-detail .cd-title').waitFor({ timeout: 5000 })
const mapClickedTitle = (await page.locator('.candidate-detail .cd-title').innerText()).trim()
ok('map candidate click updates detail', mapClickedTitle.startsWith('cand_'))
if (walkingMode) ok('candidate detail explains walking-network evidence', (await page.locator('.candidate-detail').innerText()).includes('真实步行路网与多目标优化依据'))

// List click also updates detail
const rows = page.locator('.candidate-row')
const rowCount = await rows.count()
ok('candidate list has rows', rowCount > 0)
const target = rowCount > 1 ? rows.nth(Math.min(1, rowCount - 1)) : rows.first()
const targetId = (await target.locator('.cand-id').innerText()).trim()
await target.click()
await page.waitForTimeout(300)
ok('list candidate click updates detail', (await page.locator('.candidate-detail .cd-title').innerText()).trim() === targetId)

// Refresh recovery
await page.reload({ waitUntil: 'networkidle' })
await page.locator('.result-panel .rp-tabs').waitFor({ timeout: 30000 })
ok('result reloads after page refresh', (await page.locator('.result-panel .rp-title').innerText()).length > 0)
ok('layer rendered hook remains after refresh', (await rendered()).split(',').includes('candidates'))

// Panel collapse + viewport matrix
await page.locator('.station-toggle').first().click()
ok('left panel collapses', !(await page.locator('.left-pane').isVisible()))
await page.locator('.station-toggle').first().click()
ok('left panel expands', await page.locator('.left-pane').isVisible())
for (const viewport of [
  { width: 1920, height: 1080 },
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
]) {
  await page.setViewportSize(viewport)
  await page.waitForTimeout(250)
  let metrics = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
    mapWidth: document.querySelector('.center-pane')?.getBoundingClientRect().width ?? 0,
    mobileTabs: getComputedStyle(document.querySelector('.mobile-tabs')).display !== 'none',
  }))
  if (metrics.mobileTabs) {
    await page.locator('.mobile-tabs button', { hasText: '地图与图层' }).click()
    await page.waitForTimeout(250)
    metrics = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
      mapWidth: document.querySelector('.center-pane')?.getBoundingClientRect().width ?? 0,
      mobileTabs: getComputedStyle(document.querySelector('.mobile-tabs')).display !== 'none',
    }))
  }
  ok(`responsive ${viewport.width}x${viewport.height}`, !metrics.overflow && metrics.mapWidth > 300, JSON.stringify(metrics))
  if (viewport.width < 1100) ok('mobile tabs visible below 1100', metrics.mobileTabs)
}

// Cancellation lifecycle on a fresh page/session (real backend, REAL data mode)
const cancelPage = await context.newPage()
cancelPage.on('pageerror', (err) => pageErrors.push(String(err)))
await cancelPage.route(/amap\.com|autonavi\.com/, (route) => route.abort())
await cancelPage.goto(BASE_URL, { waitUntil: 'networkidle' })
await cancelPage.locator('textarea.prompt-textarea').fill('分析深圳市南山区药店覆盖，推荐 2 家，服务半径 800 米')
await cancelPage.locator('[data-testid="send-prompt"]').click()
await cancelPage.locator('[data-testid="confirm-start"]').waitFor({ timeout: 25000 })
await cancelPage.locator('[data-testid="confirm-start"]').click()
await cancelPage.getByRole('button', { name: '取消任务' }).waitFor({ timeout: 15000 })
const taskUrl = cancelPage.url()
const taskId = taskUrl.split('/tasks/')[1]
await cancelPage.getByRole('button', { name: '取消任务' }).click()
let finalStatus = ''
for (let i = 0; i < 40; i += 1) {
  await cancelPage.waitForTimeout(250)
  const payload = await cancelPage.evaluate(async (id) => (await (await fetch(`/api/v1/tasks/${id}`)).json()).data, taskId)
  finalStatus = payload?.status || ''
  if (['CANCELLED', 'FAILED', 'COMPLETED'].includes(finalStatus)) break
}
ok('cancel task reaches terminal CANCELLED', finalStatus === 'CANCELLED', finalStatus)
ok('cancelled task leaves no result view', (await cancelPage.locator('.result-panel .rp-title').count()) === 0)
await cancelPage.close()

ok('no browser page errors', pageErrors.length === 0, pageErrors.join('; '))
console.log(JSON.stringify({ baseUrl: BASE_URL, checks: checks.length, passed: checks.filter((c) => c.ok).length, pageErrors }, null, 2))
await browser.close()
