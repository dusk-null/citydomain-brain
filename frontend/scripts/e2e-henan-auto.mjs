/**
 * 用户场景回归：输入“分析河南师范大学附近2km的药店” → 自动评估新增数量并直接开始 REAL 分析。
 * 验证：AMap POI 文本搜索纠正到新乡市河南师范大学；OSM 在线真实数据兜底；任务 COMPLETED；非 MOCK。
 * 前置：前后端已启动，且 backend/.env 有高德/DeepSeek Key、外网可访问 OSM API。
 */
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const API = process.env.E2E_API_BASE || 'http://127.0.0.1:8000'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const log = (...parts) => console.log('[henan-auto]', ...parts)
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const errors = []
page.on('console', (msg) => { if (msg.type() === 'error') errors.push(`console: ${msg.text()}`) })
page.on('pageerror', (err) => errors.push(`pageerror: ${String(err)}`))
try {
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.context-bar', { timeout: 30000 })
  const input = page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]')
  await input.fill('分析河南师范大学附近2km的药店')
  await input.press('Enter')
  await page.waitForURL(/\/tasks\/task_/, { timeout: 120000 })
  const taskId = page.url().split('/').pop()
  log('auto-started task:', taskId)
  await page.waitForSelector('.rp-title', { timeout: 120000 })
  await page.waitForSelector('.metric-card', { timeout: 120000 })
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 60000 })
  await page.waitForTimeout(1000)
  const resp = await fetch(`${API}/api/v1/tasks/${taskId}/result`)
  if (!resp.ok) throw new Error(`result HTTP ${resp.status}: ${await resp.text()}`)
  const result = (await resp.json()).data
  const region = result.region
  if (!String(region.formattedAddress || region.name || '').includes('河南师范大学') || !String(region.city || '').includes('新乡市')) {
    throw new Error(`区域地理编码错误：${JSON.stringify({ name: region.name, city: region.city, formattedAddress: region.formattedAddress })}`)
  }
  if (region.regionType !== 'ADDRESS_BUFFER' || region.radiusMeters !== 2000) throw new Error('区域应为 2km 地址缓冲区')
  const count = result.parameters.newFacilityCount
  if (count.source !== 'AUTO_ESTIMATED' || count.effectiveValue < 1 || count.effectiveValue > 12) throw new Error(`自动评估新增数量错误：${JSON.stringify(count)}`)
  if (result.dataMode.effectiveDataMode !== 'REAL') throw new Error(`必须是 REAL 数据：${result.dataMode.effectiveDataMode}`)
  for (const ds of result.datasets) {
    if (ds.dataMode !== 'REAL' || ds.provider === 'MOCK') throw new Error(`发现非真实数据集：${JSON.stringify(ds)}`)
  }
  if (!result.optimization.hasSolution) throw new Error('应产出 MCLP 组合优化结果')
  const roadCount = result.datasets.find((d) => d.datasetType === 'ROAD')?.featureCount ?? 0
  if (roadCount <= 0) throw new Error('OSM 在线兜底应返回真实道路')
  const chips = (await page.locator('.context-bar').innerText()).replace(/\n+/g, ' | ')
  log('REAL result:', JSON.stringify({ region: region.formattedAddress, areaKm2: +(region.areaSquareMeters / 1e6).toFixed(2), autoCount: count.effectiveValue, roads: roadCount, datasets: result.datasets.map((d) => `${d.datasetType}:${d.provider}:${d.dataMode}`), optimization: result.optimization.status }))
  log('context chips:', chips)
  if (errors.length) throw new Error(errors.join(' ; '))
  await page.screenshot({ path: path.join(OUT, '24-henan-real-auto.png'), animations: 'disabled' })
  log('ALL GOOD — 自动评估新增数量并直接开始 REAL 分析；未使用 MOCK')
} catch (err) {
  console.error('[henan-auto] FAILED', err)
  process.exitCode = 1
} finally {
  await browser.close()
}
