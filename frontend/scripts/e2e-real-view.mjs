/**
 * 可选：打开一个已完成的 REAL 任务（如地址缓冲区任务）做截图核验。
 * 自动适配当前地图引擎（高德 JS API 2.0 / 内置 SVG 矢量地图）。
 * 运行：$env:E2E_TASK_ID="task_xxx"; node scripts/e2e-real-view.mjs
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const taskId = process.env.E2E_TASK_ID
if (!taskId) {
  console.error('E2E_TASK_ID is required')
  process.exit(1)
}
fs.mkdirSync(OUT, { recursive: true })
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const errors = []
page.on('console', (msg) => {
  if (msg.type() === 'error') errors.push(msg.text())
})
page.on('pageerror', (err) => errors.push(String(err)))
try {
  await page.goto(`${BASE}/tasks/${taskId}`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.amap-root, svg.map-svg', { timeout: 30000 })
  const isAmap = (await page.locator('.amap-root').count()) > 0
  const SEL = isAmap
    ? { facility: '.cdb-amap-facility', candidate: '.cdb-amap-candidate', picked: '.cdb-amap-candidate.picked' }
    : { facility: '.pt-facility', candidate: '.pt-candidate', picked: '.pt-candidate.picked' }
  console.log('[real-view] map engine:', isAmap ? 'AMap JS API 2.0' : 'built-in vector')
  await page.waitForSelector('.rp-title', { timeout: 60000 })
  await page.waitForFunction((sel) => document.querySelectorAll(sel).length > 0, SEL.facility, { timeout: 30000 })
  await page.waitForFunction((sel) => document.querySelectorAll(sel).length > 0, SEL.picked, { timeout: 30000 })
  if (isAmap) {
    await page.waitForFunction(
      () => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'),
      null,
      { timeout: 30000 },
    )
  }
  await page.waitForTimeout(1500)
  const info = await page.evaluate((sel) => ({
    title: document.querySelector('.rp-title')?.textContent?.trim(),
    badges: Array.from(document.querySelectorAll('.rp-title-row .badge')).map((b) => b.textContent?.trim()),
    facilities: document.querySelectorAll(sel.facility).length,
    candidates: document.querySelectorAll(sel.candidate).length,
    picked: document.querySelectorAll(sel.picked).length,
    layers: document.querySelectorAll('.lc-row').length,
    amapRenderedLayers: document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? null,
    summary: document.querySelector('.metric-summary .metric-card')?.textContent?.replace(/\s+/g, ' ').trim(),
  }), SEL)
  console.log('[real-view]', JSON.stringify(info))
  await page.screenshot({ path: path.join(OUT, '09-real-analysis.png'), animations: 'disabled' })

  // 图层控制中打开道路图层（真实 OSM 5665 条线，验证大图层懒加载与渲染）
  const roadRow = page.locator('.lc-row').filter({ hasText: '道路' })
  const roadResponse = page.waitForResponse(
    (resp) => resp.url().includes('/layers/roads') && resp.status() === 200,
    { timeout: 20000 },
  )
  await roadRow.locator('input[type=checkbox]').check()
  await roadResponse
  if (isAmap) {
    await page.waitForFunction(
      () => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('roads'),
      null,
      { timeout: 30000 },
    )
    await page.waitForTimeout(1200)
    console.log('[real-view] roads layer lazy-loaded by AMap engine')
  } else {
    await page.waitForFunction(() => document.querySelectorAll('.line-roads').length > 0, null, { timeout: 20000 })
    console.log('[real-view] road line paths:', await page.locator('.line-roads').count())
  }

  // 先收起图层面板，避免它遮挡地图右上区域的候选点标记
  const collapseBtn = page.locator('.lc-head .link-btn')
  if ((await collapseBtn.innerText()).trim() === '收起') await collapseBtn.click()
  // 点击地图上的 MCLP 选中候选点，验证 marker click → 候选详情联动
  await page.locator(SEL.picked).first().click()
  await page.waitForSelector('.candidate-detail .cd-title', { timeout: 8000 })
  await page.waitForTimeout(700)
  console.log('[real-view] map candidate click detail:', (await page.locator('.candidate-detail .cd-title').innerText()).trim())
  await page.screenshot({ path: path.join(OUT, '10-real-candidates.png'), animations: 'disabled' })
  if (errors.length) throw new Error(errors.join(' ; '))
  console.log('[real-view] ALL GOOD')
} catch (err) {
  console.error('[real-view] FAILED', err)
  try {
    await page.screenshot({ path: path.join(OUT, 'real-view-failure.png'), animations: 'disabled' })
    console.log('[real-view] BODY:', (await page.locator('body').innerText()).slice(0, 900).replace(/\n/g, ' | '))
  } catch {
    /* ignore */
  }
  process.exitCode = 1
} finally {
  await browser.close()
}
