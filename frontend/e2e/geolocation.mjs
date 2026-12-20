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
const PROMPT = '以我为中心，附近 2km 的药店分布'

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
await send(success.page)
ok('prompt is recognized and sends fresh Xinxiang userLocation', success.requests.length === 1 && success.requests[0].userLocation?.longitude === 113.926 && success.requests[0].userLocation?.latitude === 35.302 && success.requests[0].userLocation?.accuracy === 22, JSON.stringify(success.requests))
const firstChat = await success.page.locator('.chat-list').innerText()
ok('reply is a 2km buffer around browser point, not Yulong/Lijiang', firstChat.includes('我的位置附近 2000 米') && firstChat.includes('12.56 km²') && !firstChat.includes('玉龙') && !firstChat.includes('丽江'), firstChat.slice(-600))
ok('ordinary message leaves confirmation pending and does not create a task', (await success.page.locator('[data-testid="confirm-start"]').count()) === 1)
// Move the device and ask again: the stored old position must not be reused.
await successContext.setGeolocation({ longitude: 113.95, latitude: 35.315, accuracy: 18 })
await send(success.page)
const second = success.requests[1]?.userLocation
ok('relocation forces a new browser request and never reuses old cached coords', second?.longitude === 113.95 && second?.latitude === 35.315 && second?.accuracy === 18, JSON.stringify(success.requests))
const logsAfterRelocation = await success.page.evaluate(() => window.__geoLogs)
ok('relocation calls browser Geolocation again with maximumAge 0', logsAfterRelocation.filter((entry) => entry.type === 'call').length === 3 && logsAfterRelocation.filter((entry) => entry.type === 'call').every((entry) => entry.maximumAge === 0))
await successContext.close()

// 2. Permission denied: explicit error, no userLocation sent, no region locked.
const deniedContext = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const denied = await newPage(deniedContext, false, true)
ok('permission denied shows explicit map error', (await denied.page.locator('.geo-error').innerText()).includes('定位权限被拒绝'))
ok('permission denied leaves map unlocated', (await denied.page.locator('.amap-root').getAttribute('data-geolocated')) === 'false')
await send(denied.page)
const deniedReply = await denied.page.locator('.chat-list').innerText()
ok('permission denied sends no userLocation', denied.requests.length === 1 && denied.requests[0].userLocation === undefined, JSON.stringify(denied.requests))
ok('permission denied returns LOCATION_REQUIRED and no region card', deniedReply.includes('还没有拿到浏览器定位') && (await denied.page.locator('.region-confirm-card').count()) === 0)
await deniedContext.close()

// 3. Coarse network-style accuracy is rejected and not silently accepted as a precise point.
const coarseContext = await browser.newContext({ viewport: { width: 1440, height: 900 }, geolocation: { longitude: 113.926, latitude: 35.302, accuracy: 30000 }, permissions: ['geolocation'] })
const coarse = await newPage(coarseContext)
ok('coarse accuracy shows explicit insufficient-accuracy error', (await coarse.page.locator('.geo-error').innerText()).includes('定位精度不足'))
ok('coarse accuracy does not mark map as located', (await coarse.page.locator('.amap-root').getAttribute('data-geolocated')) === 'false')
await send(coarse.page)
ok('coarse accuracy sends no userLocation and locks no region', coarse.requests.length === 1 && coarse.requests[0].userLocation === undefined && (await coarse.page.locator('.region-confirm-card').count()) === 0)
await coarseContext.close()

ok('no browser page errors in geolocation E2E', pageErrors.length === 0, pageErrors.join('; '))
console.log(JSON.stringify({ checks: checks.length, passed: checks.filter((c) => c.ok).length, pageErrors }, null, 2))
await browser.close()
