/**
 * 可选：打开一个已完成的 REAL 任务（如地址缓冲区任务）做截图核验。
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
  await page.waitForSelector('.rp-title', { timeout: 60000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-facility').length > 0, null, { timeout: 30000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-candidate.picked').length > 0, null, { timeout: 30000 })
  await page.waitForTimeout(1500)
  const info = await page.evaluate(() => ({
    title: document.querySelector('.rp-title')?.textContent?.trim(),
    badges: Array.from(document.querySelectorAll('.rp-title-row .badge')).map((b) => b.textContent?.trim()),
    facilities: document.querySelectorAll('.pt-facility').length,
    candidates: document.querySelectorAll('.pt-candidate').length,
    picked: document.querySelectorAll('.pt-candidate.picked').length,
    layers: document.querySelectorAll('.lc-row').length,
    summary: document.querySelector('.metric-summary .metric-card')?.textContent?.replace(/\s+/g, ' ').trim(),
  }))
  console.log('[real-view]', JSON.stringify(info))
  await page.screenshot({ path: path.join(OUT, '09-real-analysis.png'), animations: 'disabled' })
  // 图层控制中打开道路图层（真实 OSM 5665 条线，验证大图层懒加载与渲染）
  const roadRow = page.locator('.lc-row').filter({ hasText: '道路' })
  await roadRow.locator('input[type=checkbox]').check()
  await page.waitForFunction(() => document.querySelectorAll('.line-roads').length > 0, null, { timeout: 20000 })
  console.log('[real-view] road line paths:', await page.locator('.line-roads').count())
  await page.locator('.rp-tabs .tab').filter({ hasText: '候选点' }).click()
  await page.locator('.candidate-row').first().click()
  await page.waitForSelector('.candidate-detail .cd-title', { timeout: 5000 })
  await page.waitForTimeout(500)
  await page.screenshot({ path: path.join(OUT, '10-real-candidates.png'), animations: 'disabled' })
  if (errors.length) throw new Error(errors.join(' ; '))
  console.log('[real-view] ALL GOOD')
} catch (err) {
  console.error('[real-view] FAILED', err)
  try {
    await page.screenshot({ path: path.join(OUT, 'real-view-failure.png'), animations: 'disabled' })
  } catch {
    /* ignore */
  }
  process.exitCode = 1
} finally {
  await browser.close()
}
