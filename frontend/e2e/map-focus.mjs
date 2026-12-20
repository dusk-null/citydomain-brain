/**
 * Map-state priority regression E2E (Vector engine, deterministic by blocking AMap JS).
 * Requires backend + Vite. Synthesizes browser geolocation near Pingyuan Lake.
 * Run: cd frontend && npm run test:e2e:focus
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
const PROMPT_REGION = '分析新乡站附近1km药店'
function ok(name, condition, detail = '') {
  checks.push(Boolean(condition))
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
async function makePage({ delayGps = 0 } = {}) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: PIN, permissions: ['geolocation'] })
  const page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  await page.route(/amap\.com|autonavi\.com/, (route) => route.abort())
  if (delayGps) {
    await page.addInitScript((delay) => {
      const original = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
      navigator.geolocation.getCurrentPosition = function (success, error, options) {
        return original((pos) => setTimeout(() => success(pos), delay), error, options)
      }
    }, delayGps)
  }
  await page.goto(`${BASE_URL}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)
  return { context, page }
}
async function send(page, text, wait = 6000) {
  await page.locator('textarea.prompt-textarea').fill(text)
  await page.locator('[data-testid="send-prompt"]').click()
  await page.waitForTimeout(wait)
}
const focusMarker = (page) => page.locator('.focus-location-marker')

// 1+2+5+6+10+7: initial Pingyuan → explicit Xinxiang station → 1km region → map focus superseded but draft preserved → explicit current relocation.
{
  const { context, page } = await makePage()
  await page.waitForTimeout(2600)
  ok('initial browser location shows current-position marker', (await page.locator('.user-location').count()) === 1)
  await send(page, '地图定位到新乡站')
  ok('explicit map focus shows Xinxiang station marker', (await focusMarker(page).count()) === 1 && (await focusMarker(page).textContent()).includes('新乡站'))
  const poiStatus = await page.locator('[data-testid="selected-location-status"]').innerText()
  ok('explicit POI becomes selected context with source and WGS84 disclosure', poiStatus.includes('当前选定位置：新乡站') && poiStatus.includes('位置来源：地图地点') && poiStatus.includes('坐标系：WGS84'), poiStatus)
  ok('pure map focus does not create analysis region', (await page.locator('.station-region').innerText()) === '未选择分析区域')
  await send(page, PROMPT_REGION, 9000)
  const chat = await page.locator('.chat-list').innerText()
  ok('region is the Xinxiang station 1km buffer', chat.includes('河南省新乡市卫滨区新乡站') && chat.includes('3.14 km²') && chat.includes('1000 米'))
  ok('region fit supersedes and clears old map focus marker', (await focusMarker(page).count()) === 0)
  ok('current-position data marker is retained independently', (await page.locator('.user-location').count()) === 1)
  ok('confirm draft/token card remains after region fit', (await page.locator('.region-confirm-card').count()) === 1 && (await page.locator('[data-testid="confirm-start"]').isEnabled()))
  await send(page, '定位到深圳市南山区')
  ok('new explicit map focus moves map away without clearing draft', (await focusMarker(page).count()) === 1 && (await focusMarker(page).textContent()).includes('南山区'))
  ok('map focus update preserves existing region and confirmationToken', (await page.locator('.station-region').innerText()).includes('新乡站') && (await page.locator('.region-confirm-card').count()) === 1 && (await page.locator('[data-testid="confirm-start"]').isEnabled()))
  await send(page, '把地图移动到新乡站')
  ok('latest explicit focus wins over earlier focus', (await focusMarker(page).textContent()).includes('新乡站'))
  await context.setGeolocation({ longitude: 113.95, latitude: 35.315, accuracy: 18 })
  await send(page, '重新定位到当前位置')
  ok('explicit real-GPS relocation moves focus to browser point', (await focusMarker(page).count()) === 1 && (await focusMarker(page).textContent()).includes('我的真实位置'))
  const gpsStatus = await page.locator('[data-testid="selected-location-status"]').innerText()
  ok('explicit GPS updates selected context to BROWSER_GPS with accuracy', gpsStatus.includes('当前选定位置：我的真实位置') && gpsStatus.includes('位置来源：浏览器定位') && gpsStatus.includes('定位精度'), gpsStatus)
  await context.close()
}

// 3: delayed old browser geolocation callback must not reclaim a map after region fit.
{
  const { context, page } = await makePage({ delayGps: 6500 })
  await send(page, '定位到新乡站', 2500)
  await send(page, PROMPT_REGION, 9000)
  ok('delayed old geolocation callback does not override region center', (await page.locator('.station-region').innerText()).includes('新乡站') && (await focusMarker(page).count()) === 0)
  ok('delayed old callback does not resurrect current-position marker over region', (await page.locator('.user-location').count()) === 0)
  await context.close()
}

// 4: refresh restores the explicit map focus (sessionStorage), and initial browser geolocation does not reclaim it.
{
  const { context, page } = await makePage()
  await page.waitForTimeout(2600)
  await send(page, '定位到新乡站')
  ok('focus is present before reload', (await focusMarker(page).count()) === 1)
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(3500)
  ok('refresh restores explicit Xinxiang focus marker', (await focusMarker(page).count()) === 1 && (await focusMarker(page).textContent()).includes('新乡站'))
  ok('initial browser geolocation does not show current marker while explicit focus restored', (await page.locator('.user-location').count()) === 0)
  await context.close()
}

// C: after a real analysis region is restored on refresh, the map must fit that region, not browser geolocation.
{
  const { context, page } = await makePage()
  await page.waitForTimeout(2600)
  ok('analysis-region refresh scenario starts with current-position marker', (await page.locator('.user-location').count()) === 1)
  await send(page, '定位到新乡站')
  await send(page, PROMPT_REGION, 9000)
  ok('analysis region is locked before refresh', (await page.locator('.station-region').innerText()).includes('新乡站') && (await page.locator('.region-confirm-card').count()) === 1)
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(4000)
  ok('refresh restores current analysis region label', (await page.locator('.station-region').innerText()).includes('新乡站'))
  ok('refresh restores region polygon on a visible map area', (await page.locator('.poly-region').count()) > 0 && Boolean(await page.locator('.poly-region').first().boundingBox()))
  ok('refresh after region does not auto-show Pingyuan current marker', (await page.locator('.user-location').count()) === 0)
  ok('refresh after region does not show old explicit map focus', (await focusMarker(page).count()) === 0)
  await context.close()
}

// D: direct analysis around Pingyuan Lake fits the Pingyuan Lake region correctly.
{
  const { context, page } = await makePage()
  await page.waitForTimeout(2600)
  await send(page, '分析平原湖附近1km药店', 9000)
  ok('direct Pingyuan analysis resolves its region', (await page.locator('.station-region').innerText()).includes('平原湖') && (await page.locator('.region-confirm-card').count()) === 1)
  const regionBox = await page.locator('.poly-region').first().boundingBox()
  ok('direct Pingyuan analysis region is visible and fitted', Boolean(regionBox) && regionBox.x < 1440 && regionBox.y < 900 && regionBox.x + regionBox.width > 0 && regionBox.y + regionBox.height > 0)
  await context.close()
}

ok('no page errors in focus regression E2E', pageErrors.length === 0, pageErrors.join('; '))
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter(Boolean).length, pageErrors }, null, 2))
await browser.close()
