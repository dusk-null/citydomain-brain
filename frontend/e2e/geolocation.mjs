/**
 * Phase geolocation regression E2E (requires running backend + Vite dev server):
 *   cd frontend && npm run dev
 *   cd frontend && npm run test:e2e:geo
 * Uses existing playwright-core + local Chrome/Edge and real AMap JS API.
 * It injects synthetic browser geolocation values; no real user location leaves the machine.
 */
import { existsSync } from 'node:fs'
import { chromium } from 'playwright-core'

const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const executablePath = process.env.E2E_CHROME_PATH || ['C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find((p) => existsSync(p))
if (!executablePath) throw new Error('No Chrome/Edge executable; set E2E_CHROME_PATH')
const browser = await chromium.launch({ headless: true, executablePath })
const checks = []
const pageErrors = []
function ok(name, condition, detail = '') {
  checks.push({ name, ok: Boolean(condition) })
  if (!condition) throw new Error(`FAILED: ${name} ${detail}`)
}
const PROMPT = '分析当前位置2km内药店'

async function newPage(context, wrapGeolocation = false, denyGeolocation = false) {
  const page = await context.newPage()
  page.on('pageerror', (err) => pageErrors.push(String(err)))
  const requests = []
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/agent/chat/stream') && req.method() === 'POST') {
      try { requests.push(JSON.parse(req.postData() || '{}')) } catch { /* ignore */ }
    }
  })
  if (wrapGeolocation || denyGeolocation) {
    await page.addInitScript((deny) => {
      window.__geoLogs = []
      if (deny) {
        navigator.geolocation.getCurrentPosition = function (_success, error) {
          setTimeout(() => error?.({ code: 1, message: 'User denied Geolocation', PERMISSION_DENIED: 1, POSITION_UNAVAILABLE: 2, TIMEOUT: 3 }), 5)
        }
      } else {
        const original = navigator.geolocation.getCurrentPosition.bind(navigator.geolocation)
        navigator.geolocation.getCurrentPosition = function (success, error, options) {
          window.__geoLogs.push({ type: 'call', maximumAge: options?.maximumAge ?? null, enableHighAccuracy: options?.enableHighAccuracy ?? null })
          return original((pos) => {
            window.__geoLogs.push({ type: 'success', longitude: pos.coords.longitude, latitude: pos.coords.latitude, accuracy: pos.coords.accuracy })
            success(pos)
          }, (err) => {
            window.__geoLogs.push({ type: 'error', code: err.code })
            error?.(err)
          }, options)
        }
      }
    }, denyGeolocation)
  }
  await page.goto(`${BASE_URL}/workspace`, { waitUntil: 'networkidle' })
  await page.waitForTimeout(9000)
  return { page, requests }
}
async function send(page, text = PROMPT) {
  await page.locator('textarea.prompt-textarea').fill(text)
  await page.locator('[data-testid="send-prompt"]').click()
  await page.waitForTimeout(7500)
}

// 1. Browser geolocation near Xinxiang Pingyuan Lake (synthetic override), real AMap JS engine loaded.
const successContext = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: { longitude: 113.926, latitude: 35.302, accuracy: 22 }, permissions: ['geolocation'] })
const success = await newPage(successContext, true)
ok('real AMap engine is ready', (await success.page.locator('.amap-root').getAttribute('data-ready')) === 'true')
const initialLogs = await success.page.evaluate(() => window.__geoLogs)
const initialCalls = initialLogs.filter((entry) => entry.type === 'call')
ok('initial geolocation uses one browser API call, not two engine/plugin calls', initialCalls.length === 1, JSON.stringify(initialLogs))
ok('browser geolocation overrides return the device point', initialLogs.some((entry) => entry.type === 'success' && entry.longitude === 113.926 && entry.latitude === 35.302 && entry.accuracy === 22), JSON.stringify(initialLogs))
ok('geolocation requests use enableHighAccuracy + maximumAge 0', initialCalls[0]?.enableHighAccuracy === true && initialCalls[0]?.maximumAge === 0)
ok('map marker label shows browser accuracy', (await success.page.locator('.map-root').innerText()).includes('我的位置 · 约 ±22 m'))
const selectedStatus = await success.page.locator('[data-testid="selected-location-status"]').innerText()
ok('initial GPS becomes selected location context with source and accuracy', selectedStatus.includes('当前选定位置：我的真实位置') && selectedStatus.includes('位置来源：浏览器定位') && selectedStatus.includes('定位精度') && selectedStatus.includes('22 m'), selectedStatus)
await send(success.page)
const firstPayload = success.requests[0]
ok('default current-location prompt uses selected BROWSER_GPS context', success.requests.length === 1 && firstPayload.userLocation?.longitude === 113.926 && firstPayload.userLocation?.latitude === 35.302 && firstPayload.userLocation?.accuracy === 22 && firstPayload.locationContext?.source === 'BROWSER_GPS' && firstPayload.locationContext?.coordinates?.longitude === 113.926 && firstPayload.locationContext?.accuracy === 22 && !firstPayload.requireBrowserGps, JSON.stringify(firstPayload))
const logsAfterDefaultPrompt = await success.page.evaluate(() => window.__geoLogs)
ok('default current-location prompt does NOT re-call browser Geolocation', logsAfterDefaultPrompt.filter((entry) => entry.type === 'call').length === 1, JSON.stringify(logsAfterDefaultPrompt))
const firstChat = await success.page.locator('.chat-list').innerText()
ok('reply is a 2km buffer around selected browser point with source disclosure', firstChat.includes('我的真实位置附近 2000 米') && firstChat.includes('中心位置来源：浏览器定位') && firstChat.includes('12.56 km²') && !firstChat.includes('玉龙') && !firstChat.includes('丽江'), firstChat.slice(-600))
ok('ordinary message leaves confirmation pending and does not create a task', (await success.page.locator('[data-testid="confirm-start"]').count()) === 1)
// Move the device: generic "当前位置" still uses selected context, only explicit real-GPS prompt refreshes.
await successContext.setGeolocation({ longitude: 113.95, latitude: 35.315, accuracy: 18 })
await send(success.page)
const genericAgain = success.requests[1]
ok('generic current prompt reuses selected context instead of new GPS', genericAgain?.locationContext?.coordinates?.longitude === 113.926 && genericAgain?.userLocation?.longitude === 113.926, JSON.stringify(genericAgain))
const logsAfterGeneric = await success.page.evaluate(() => window.__geoLogs)
ok('generic current prompt still makes no fresh Geolocation call', logsAfterGeneric.filter((entry) => entry.type === 'call').length === 1, JSON.stringify(logsAfterGeneric))
await send(success.page, '分析我真实当前位置2km内药店')
const realGps = success.requests[2]
ok('explicit real-GPS prompt sends fresh browser coords and requireBrowserGps', realGps?.requireBrowserGps === true && realGps?.userLocation?.longitude === 113.95 && realGps?.userLocation?.latitude === 35.315 && realGps?.userLocation?.accuracy === 18 && realGps?.locationContext?.source === 'BROWSER_GPS' && realGps?.locationContext?.coordinates?.longitude === 113.95, JSON.stringify(realGps))
const logsAfterRealGps = await success.page.evaluate(() => window.__geoLogs)
ok('explicit real-GPS prompt calls browser Geolocation again with maximumAge 0', logsAfterRealGps.filter((entry) => entry.type === 'call').length === 2 && logsAfterRealGps.filter((entry) => entry.type === 'call').every((entry) => entry.maximumAge === 0), JSON.stringify(logsAfterRealGps))
await successContext.close()

// 2. Permission denied: explicit error, no userLocation sent, no region locked.
const deniedContext = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const denied = await newPage(deniedContext, false, true)
ok('permission denied shows explicit map error', (await denied.page.locator('.geo-error').innerText()).includes('定位权限被拒绝'))
ok('permission denied leaves map unlocated', (await denied.page.locator('.amap-root').getAttribute('data-geolocated')) === 'false')
await send(denied.page)
const deniedReply = await denied.page.locator('.chat-list').innerText()
ok('permission denied sends no location context or legacy userLocation', denied.requests.length === 1 && denied.requests[0].userLocation === undefined && denied.requests[0].locationContext === undefined, JSON.stringify(denied.requests))
ok('permission denied returns LOCATION_REQUIRED and no region card', deniedReply.includes('当前位置上下文') && (await denied.page.locator('.region-confirm-card').count()) === 0)
await deniedContext.close()

// 3. Coarse network-style accuracy is rejected and not silently accepted as a precise point.
const coarseContext = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: { longitude: 113.926, latitude: 35.302, accuracy: 30000 }, permissions: ['geolocation'] })
const coarse = await newPage(coarseContext)
ok('coarse accuracy shows explicit insufficient-accuracy error', (await coarse.page.locator('.geo-error').innerText()).includes('定位精度不足'))
ok('coarse accuracy does not mark map as located', (await coarse.page.locator('.amap-root').getAttribute('data-geolocated')) === 'false')
await send(coarse.page)
ok('coarse accuracy sends no location context and locks no region', coarse.requests.length === 1 && coarse.requests[0].userLocation === undefined && coarse.requests[0].locationContext === undefined && (await coarse.page.locator('.region-confirm-card').count()) === 0)
await coarseContext.close()

ok('no browser page errors in geolocation E2E', pageErrors.length === 0, pageErrors.join('; '))
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter((c) => c.ok).length, pageErrors }, null, 2))
await browser.close()
