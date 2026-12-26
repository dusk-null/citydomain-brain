/**
 * Unified Selected Location Context E2E (Vector engine deterministic fallback).
 * Requires backend + Vite dev server. Synthetic browser GPS = Pingyuan Lake area.
 * Run: cd frontend && npm run test:e2e:location
 */
import { existsSync } from 'node:fs'
import { chromium } from 'playwright-core'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const executablePath = process.env.E2E_CHROME_PATH || ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find((p) => existsSync(p))
if (!executablePath) throw new Error('No Chrome/Edge executable; set E2E_CHROME_PATH')
const browser = await chromium.launch({ headless: true, executablePath })
const checks = []
const pageErrors = []
const PIN = { longitude: 114.0576, latitude: 35.301, accuracy: 22 }
function ok(name, condition, detail = '') {
  checks.push(Boolean(condition))
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
async function makePage({ denyGps = false } = {}) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, ...(denyGps ? {} : { geolocation: PIN, permissions: ['geolocation'] }) })
  const page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  await page.route(/amap\.com|autonavi\.com/, (route) => route.abort())
  await page.addInitScript(() => {
    window.__geoLogs = []
    const original = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
    navigator.geolocation.getCurrentPosition = function (success, error, options) {
      window.__geoLogs.push({ type: 'call', maximumAge: options?.maximumAge ?? null })
      return original((pos) => { window.__geoLogs.push({ type: 'success', longitude: pos.coords.longitude, latitude: pos.coords.latitude, accuracy: pos.coords.accuracy }); success(pos) }, (err) => { window.__geoLogs.push({ type: 'error', code: err.code }); error?.(err) }, options)
    }
  })
  const requests = []
  const results = []
  page.on('request', (req) => {
    if (req.url().includes('/agent/chat/stream') && req.method() === 'POST') {
      try { requests.push(JSON.parse(req.postData() || '{}')) } catch { /* ignore */ }
    }
  })
  page.on('response', async (res) => {
    if (!res.url().includes('/agent/chat/stream') || res.request().method() !== 'POST') return
    try {
      const text = await res.text()
      for (const block of text.split('\n\n')) {
        const dataLine = block.split('\n').find((line) => line.startsWith('data:'))
        if (!dataLine) continue
        try {
          const event = JSON.parse(dataLine.slice(5).trim())
          if (event.parseSource) results.push(event)
        } catch { /* ignore keepalive */ }
      }
    } catch { /* ignore closed stream */ }
  })
  await page.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1700)
  await page.waitForTimeout(4000)
  return { context, page, requests, results }
}
async function send(page, text, wait = 8500) {
  await page.locator('textarea.prompt-textarea').fill(text)
  await page.locator('[data-testid="send-prompt"]').click()
  await page.waitForTimeout(wait)
}
const selectedStatus = (page) => page.locator('[data-testid="selected-location-status"]').innerText()
const geoLogs = (page) => page.evaluate(() => window.__geoLogs)
const lastResult = (results) => results.at(-1)

// Full product flow: Pingyuan GPS → Xinxiang station POI → current analysis 2km → Zhengzhou POI → current analysis 2km → explicit real GPS.
{
  const { context, page, requests, results } = await makePage()
  ok('initial browser GPS becomes selected BROWSER_GPS context', (await selectedStatus(page)).includes('当前选定位置：我的真实位置') && (await selectedStatus(page)).includes('位置来源：浏览器定位') && (await selectedStatus(page)).includes('定位精度'))
  ok('initial browser GPS called once', (await geoLogs(page)).filter((entry) => entry.type === 'call').length === 1)
  await send(page, '将当前位置改成新乡站')
  ok('position-change MAP_FLY_TO updates selected context to 新乡站 / 地图地点', (await selectedStatus(page)).includes('当前选定位置：新乡站') && (await selectedStatus(page)).includes('位置来源：地图地点') && (await page.locator('.focus-location-marker').count()) === 1)
  await send(page, '分析当前位置2km内药店')
  const firstCtx = requests[1]?.locationContext
  ok('current analysis sends MAP_POI locationContext, no legacy userLocation', firstCtx?.source === 'MAP_POI' && firstCtx?.name === '新乡站' && firstCtx?.coordinates?.longitude === 113.85361453 && firstCtx?.coordinates?.latitude === 35.30711007 && requests[1]?.userLocation === undefined, JSON.stringify(requests[1]))
  ok('MAP_POI current analysis makes no fresh Geolocation call', (await geoLogs(page)).filter((entry) => entry.type === 'call').length === 1)
  ok('MAP_POI current region is centered on 新乡站 with 2km buffer', lastResult(results)?.regionResolved?.name === '新乡站附近 2000 米' && Math.abs(lastResult(results)?.regionResolved?.centroid?.[0] - 113.85361453) < 1e-5 && Math.abs(lastResult(results)?.regionResolved?.centroid?.[1] - 35.30711007) < 1e-5 && lastResult(results)?.regionResolved?.locationSource === 'MAP_POI')
  const card = await page.locator('.region-confirm-card').innerText()
  ok('confirmation card discloses center name and source', card.includes('中心地点') && card.includes('新乡站') && card.includes('中心位置来源') && card.includes('用户明确选定的地图地点') && (await page.locator('.poly-region').count()) > 0)
  ok('MAP_POI analysis does not create a task', lastResult(results)?.taskCreated == null && (await page.locator('[data-testid="confirm-start"]').isEnabled()))
  // Ordinary pan must not change selected context.
  const statusBeforePan = await selectedStatus(page)
  const box = await page.locator('.map-root .map-svg').boundingBox()
  if (box) {
    const x = box.x + box.width / 2, y = box.y + box.height / 2
    await page.locator('.map-root .map-svg').dispatchEvent('pointerdown', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: x, clientY: y })
    await page.locator('.map-root .map-svg').dispatchEvent('pointermove', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: x + 30, clientY: y + 20 })
    await page.locator('.map-root .map-svg').dispatchEvent('pointerup', { pointerId: 1, pointerType: 'mouse', button: 0, clientX: x + 30, clientY: y + 20 })
  }
  ok('ordinary map drag does not change selected location context', (await selectedStatus(page)) === statusBeforePan)
  await send(page, '定位到郑州火车站')
  ok('ambiguous 郑州火车站 does not replace 新乡站 context', (await selectedStatus(page)).includes('当前选定位置：新乡站') && lastResult(results)?.uiEvents?.some((event) => event.type === 'map_choice_required') === true)
  await send(page, '把分析中心切换到郑州站')
  ok('new explicit POI replaces selected context with 郑州站', (await selectedStatus(page)).includes('当前选定位置：郑州站') && (await selectedStatus(page)).includes('位置来源：地图地点'))
  await send(page, '分析当前位置2km内药店')
  const secondCtx = requests[4]?.locationContext
  ok('current analysis after next POI sends 郑州站 context, no GPS', secondCtx?.source === 'MAP_POI' && secondCtx?.name === '郑州站' && requests[4]?.userLocation === undefined && (await geoLogs(page)).filter((entry) => entry.type === 'call').length === 1, JSON.stringify(requests[4]))
  ok('second current region is centered on 郑州站', lastResult(results)?.regionResolved?.name === '郑州站附近 2000 米' && Math.abs(lastResult(results)?.regionResolved?.centroid?.[0] - 113.65201645) < 1e-5 && Math.abs(lastResult(results)?.regionResolved?.centroid?.[1] - 34.74693808) < 1e-5 && lastResult(results)?.regionResolved?.locationSource === 'MAP_POI')
  await context.setGeolocation({ longitude: 113.95, latitude: 35.315, accuracy: 18 })
  await send(page, '分析我真实当前位置2km内药店')
  const realPayload = requests[5]
  ok('explicit real-GPS prompt refreshes GPS and sends BROWSER_GPS context/legacy userLocation', realPayload?.requireBrowserGps === true && realPayload?.userLocation?.longitude === 113.95 && realPayload?.locationContext?.source === 'BROWSER_GPS' && realPayload?.locationContext?.accuracy === 18 && (await geoLogs(page)).filter((entry) => entry.type === 'call').length === 2, JSON.stringify(realPayload))
  ok('real-GPS region is centered on new device coordinates', lastResult(results)?.regionResolved?.name === '我的真实位置附近 2000 米' && lastResult(results)?.regionResolved?.centroid?.[0] === 113.95 && lastResult(results)?.regionResolved?.centroid?.[1] === 35.315 && lastResult(results)?.regionResolved?.locationSource === 'BROWSER_GPS' && lastResult(results)?.regionResolved?.locationAccuracyMeters === 18)
  ok('selected status reflects browser GPS with accuracy', (await selectedStatus(page)).includes('当前选定位置：我的真实位置') && (await selectedStatus(page)).includes('位置来源：浏览器定位') && (await selectedStatus(page)).includes('18 m'))
  // Refresh restores selected context and current analysis region.
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(4000)
  ok('refresh restores BROWSER_GPS selected context', (await selectedStatus(page)).includes('当前选定位置：我的真实位置') && (await selectedStatus(page)).includes('位置来源：浏览器定位'))
  ok('refresh requests location permission again without overwriting restored region', (await page.locator('.station-region').innerText()).includes('我的真实位置附近 2000 米') && (await geoLogs(page)).filter((entry) => entry.type === 'call').length === 1)
  await context.close()
}

// Real-GPS failure after a POI context: no fallback to old POI, fail closed with explicit error.
{
  const { context, page, requests, results } = await makePage({ denyGps: true })
  const callsBeforeReassign = (await geoLogs(page)).filter((entry) => entry.type === 'call').length
  await send(page, '将当前位置改成新乡站')
  ok('position-change phrase does not prefetch browser GPS when no selected context exists', (await geoLogs(page)).filter((entry) => entry.type === 'call').length === callsBeforeReassign)
  ok('POI can be selected even when permission is denied', (await selectedStatus(page)).includes('当前选定位置：新乡站'))
  await send(page, '分析当前位置2km内药店')
  ok('POI context still creates its region while GPS denied', lastResult(results)?.regionResolved?.name === '新乡站附近 2000 米')
  const before = requests.length
  await send(page, '分析我真实当前位置2km内药店')
  const deniedPayload = requests[before]
  ok('denied real-GPS prompt sends requireBrowserGps with no old POI context', deniedPayload?.requireBrowserGps === true && deniedPayload?.locationContext === undefined && deniedPayload?.userLocation === undefined, JSON.stringify(deniedPayload))
  ok('denied real-GPS returns explicit error and no fallback region', lastResult(results)?.regionResolved == null && (lastResult(results)?.regionError?.code === 'LOCATION_REQUIRED') && (await page.locator('.region-confirm-card').count()) === 0)
  await context.close()
}

ok('no page errors in selected-location E2E', pageErrors.length === 0, pageErrors.join('; '))
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter(Boolean).length, pageErrors }, null, 2))
await browser.close()
