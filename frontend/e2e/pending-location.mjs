/**
 * Real multi-turn MAP_LOCATION disambiguation E2E (real backend + real AMap provider search).
 * Frontend uses deterministic Vector map fallback (AMap JS requests aborted), while the backend
 * still calls the real AMap Place Search provider. Test place names are test data only; production
 * logic contains no place-name branches.
 */
import { existsSync } from 'node:fs'
import { chromium } from 'playwright-core'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const executablePath = process.env.E2E_CHROME_PATH || ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find((p) => existsSync(p))
if (!executablePath) throw new Error('No Chrome/Edge executable; set E2E_CHROME_PATH')
const browser = await chromium.launch({ headless: true, executablePath })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: { longitude: 114.0576, latitude: 35.301, accuracy: 22 }, permissions: ['geolocation'] })
const page = await context.newPage()
const pageErrors = []
page.on('pageerror', (error) => pageErrors.push(String(error)))
await page.route(/amap\.com|autonavi\.com/, (route) => route.abort())
await page.addInitScript(() => {
  window.__geoLogs = []
  const original = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
  navigator.geolocation.getCurrentPosition = function (success, error, options) {
    window.__geoLogs.push({ type: 'call' })
    return original(success, error, options)
  }
})
const checks = []
function ok(name, condition, detail = '') {
  checks.push({ name, ok: Boolean(condition) })
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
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
        if (event.parseSource) results.push(event)
      } catch { /* keepalive */ }
    }
  } catch { /* stream closed */ }
})
const status = async () => (await page.locator('[data-testid="selected-location-status"]').innerText()).replace(/\s+/g, ' ')
async function send(text, expectedIndex) {
  await page.locator('textarea.prompt-textarea').fill(text)
  await page.locator('[data-testid="send-prompt"]').click()
  for (let i = 0; i < 45; i += 1) {
    await page.waitForTimeout(500)
    if (results.length > expectedIndex) break
  }
  ok(`turn response arrived: ${text}`, results.length > expectedIndex, JSON.stringify(results.length))
  return results.at(-1)
}

await page.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
await page.waitForTimeout(3500)
const initialStatus = await status()
const geoBefore = (await page.evaluate(() => window.__geoLogs)).filter((entry) => entry.type === 'call').length
ok('initial browser GPS selected context', initialStatus.includes('当前选定位置：我的真实位置') && initialStatus.includes('位置来源：浏览器定位'))

const first = await send('地图，给我定位到辉县的百泉镇', 0)
ok('first turn is MAP_LOCATION choice, not analysis task', first.parseSource === 'MAP_LOCATION' && first.taskCreated == null && first.pendingInteraction?.status === 'PENDING' && (first.uiEvents ?? []).some((e) => e.type === 'map_choice_required'))
ok('first ambiguous turn does not update selectedLocation or map focus', (await status()).includes('当前选定位置：我的真实位置') && (await page.locator('.focus-location-marker').count()) === 0)

const second = await send('百泉镇张雷村', 1)
const secondIsChoice = (second.uiEvents ?? []).some((e) => e.type === 'map_choice_required')
let final = second
if (secondIsChoice) {
  ok('follow-up context pending remains and still does not update selectedLocation', second.parseSource === 'MAP_LOCATION' && second.pendingInteraction?.status === 'PENDING' && (await status()).includes('当前选定位置：我的真实位置') && (await page.locator('.focus-location-marker').count()) === 0)
  final = await send('1', 2)
} else {
  ok('follow-up unique resolution returned MAP_FLY_TO', (second.uiEvents ?? []).some((e) => e.type === 'map_fly_to'))
}
const fly = (final.uiEvents ?? []).find((e) => e.type === 'map_fly_to')
ok('explicit candidate selection resolves pending and returns provider POI MAP_FLY_TO', Boolean(fly) && final.parseSource === 'MAP_LOCATION' && final.pendingInteraction?.status === 'RESOLVED' && final.taskCreated == null && fly.data.locationSource === 'MAP_POI' && Boolean(fly.data.placeId))
const finalStatus = await status()
ok('selectedLocation equals final map-fly POI and source MAP_POI', finalStatus.includes(`当前选定位置：${fly.data.locationName}`) && finalStatus.includes('位置来源：地图地点'))
ok('map focus marker is present and consistent', (await page.locator('.focus-location-marker').count()) === 1)
ok('disambiguation turns do not trigger browser GPS or create analysis task', (await page.evaluate(() => window.__geoLogs)).filter((entry) => entry.type === 'call').length === geoBefore && final.taskCreated == null)
ok('no page errors', pageErrors.length === 0, JSON.stringify(pageErrors))

await browser.close()
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter((item) => item.ok).length, pageErrors }, null, 2))
