/**
 * 浏览器端到端冒烟（MOCK 数据，真实 DeepSeek 解析/润色如后端已配置）。
 * 前置：后端 127.0.0.1:8000（.env 已配置）+ 前端 127.0.0.1:5173 已启动。
 * 运行：node scripts/e2e-mock.mjs
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
fs.mkdirSync(OUT, { recursive: true })

function log(...args) {
  console.log('[e2e]', ...args)
}
function shot(page, name) {
  return page.screenshot({ path: path.join(OUT, name), animations: 'disabled' })
}

const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const page = await context.newPage()
const errors = []
page.on('console', (msg) => {
  if (msg.type() === 'error') {
    errors.push(`console: ${msg.text()}`)
    log('CONSOLE ERROR', msg.text())
  }
})
page.on('pageerror', (err) => {
  errors.push(`pageerror: ${String(err)}`)
  log('PAGE ERROR', String(err))
})

try {
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('text=选择或绘制一个分析区域', { timeout: 15000 })
  log('workspace loaded')
  await shot(page, '01-workspace-initial.png')

  // 1) 用地图矩形工具绘制区域（WGS84），验证鼠标交互与几何标准化
  await page.locator('.region-tabs .tab').filter({ hasText: '地图绘制' }).click()
  await page.getByRole('button', { name: '矩形绘制' }).click()
  await page.waitForTimeout(250)
  // 先缩小到更大范围再绘制，确保模拟药店不会把区域完全覆盖（全被覆盖时没有可利用的候选缺口）
  await page.locator('.zoom-controls button[title="缩小"]').click()
  await page.locator('.zoom-controls button[title="缩小"]').click()
  await page.waitForTimeout(200)
  const svg = page.locator('svg.map-svg')
  const box = await svg.boundingBox()
  if (!box) throw new Error('map svg has no bounding box')
  const x1 = box.x + box.width * 0.16
  const y1 = box.y + box.height * 0.17
  const x2 = box.x + box.width * 0.84
  const y2 = box.y + box.height * 0.84
  await page.mouse.move(x1, y1)
  await page.mouse.down()
  await page.mouse.move(x2, y2, { steps: 14 })
  await page.mouse.up()
  await page.waitForSelector('.region-selector .region-summary', { timeout: 20000 })
  const regionText = await page.locator('.region-selector .region-summary').innerText()
  log('region created:', regionText.replace(/\n/g, ' | '))
  await page.waitForTimeout(300)
  await shot(page, '02-region-drawn.png')

  // 2) 选择 MOCK 数据模式，开始分析（提示词含数量 3、半径 800 米）
  await page.locator('.prompt-card select').selectOption('MOCK')
  await page.getByRole('button', { name: '开始分析' }).click()
  await page.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  log('task route:', page.url())
  await page.waitForSelector('.rp-title', { timeout: 120000 })
  await page.waitForSelector('.metric-card', { timeout: 15000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-facility').length > 0, null, { timeout: 20000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-candidate').length > 0, null, { timeout: 20000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-candidate.picked').length > 0, null, { timeout: 20000 })
  await page.waitForFunction(() => document.querySelectorAll('.poly-coverage').length > 0, null, { timeout: 20000 })
  await page.waitForTimeout(800)
  const counts = await page.evaluate(() => ({
    facilities: document.querySelectorAll('.pt-facility').length,
    candidates: document.querySelectorAll('.pt-candidate').length,
    picked: document.querySelectorAll('.pt-candidate.picked').length,
    activeSelected: document.querySelectorAll('.pt-candidate.selected').length,
    coverage: document.querySelectorAll('.poly-coverage').length,
    uncovered: document.querySelectorAll('.poly-uncovered_areas').length,
    region: document.querySelectorAll('.poly-region').length,
    aiBadge: document.querySelector('.explanation-card .badge')?.textContent?.trim(),
    summary: document.querySelector('.explanation-card .narration')?.textContent?.slice(0, 120),
  }))
  log('result rendered:', JSON.stringify(counts))
  await shot(page, '03-result-summary.png')

  // 3) 候选点 + 详情
  await page.locator('.rp-tabs .tab').filter({ hasText: '候选点' }).click()
  await page.waitForSelector('.candidate-row', { timeout: 10000 })
  await page.locator('.candidate-row').first().click()
  await page.waitForSelector('.candidate-detail .cd-title', { timeout: 5000 })
  await page.waitForTimeout(300)
  log('candidate detail:', (await page.locator('.candidate-detail .cd-title').innerText()).trim())
  await shot(page, '04-candidates.png')

  // 4) What-if
  await page.locator('.rp-tabs .tab').filter({ hasText: '方案对比' }).click()
  await page.waitForSelector('.whatif-scenario', { timeout: 10000 })
  await page.waitForTimeout(500)
  await shot(page, '05-whatif.png')
  log('whatif scenarios:', await page.locator('.whatif-scenario').count())

  // 5) 数据与口径
  await page.locator('.rp-tabs .tab').filter({ hasText: '数据与口径' }).click()
  await page.waitForSelector('.quality .dataset-item', { timeout: 10000 })
  await page.waitForTimeout(400)
  await shot(page, '06-data-quality.png')

  // 6) 按需加载图层：勾选道路，验证独立 GeoJSON 接口与 SVG 渲染
  const roadRow = page.locator('.lc-row').filter({ hasText: '道路' })
  await roadRow.locator('input[type=checkbox]').check()
  await page.waitForFunction(() => document.querySelectorAll('.line-roads').length > 0, null, { timeout: 15000 })
  const roadLines = await page.locator('.line-roads').count()
  log('roads layer lazy-loaded, line paths:', roadLines)

  // 7) 返回工作台，触发澄清 → 提交答案 → 同一 taskId 恢复完成
  await page.locator('a.brand').click()
  await page.waitForURL(/\/workspace/, { timeout: 10000 })
  await page.waitForSelector('.region-selector .region-summary', { timeout: 10000 })
  await page.getByRole('button', { name: '只分析现状（触发澄清）' }).click()
  await page.locator('.prompt-card select').selectOption('MOCK')
  await page.getByRole('button', { name: '开始分析' }).click()
  await page.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  const clarifyTaskUrl = page.url()
  await page.waitForSelector('.clarify', { timeout: 60000 })
  log('clarification required:', (await page.locator('.clarify').innerText()).replace(/\n/g, ' | ').slice(0, 240))
  await shot(page, '07-clarification.png')
  const numInput = page.locator('.clarify input[type=number]').first()
  await numInput.fill('2')
  await page.getByRole('button', { name: '提交澄清并继续任务' }).click()
  await page.waitForSelector('.rp-title', { timeout: 90000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-facility').length > 0, null, { timeout: 20000 })
  await page.waitForTimeout(600)
  log('clarification resumed same task:', page.url() === clarifyTaskUrl, page.url())
  const resumedSummary = await page.locator('.metric-summary .metric-card').first().innerText()
  log('resumed metrics:', resumedSummary.replace(/\n/g, ' | '))
  await shot(page, '08-clarification-completed.png')

  // 8) 刷新 /tasks/:taskId：从服务端权威状态恢复结果（SSE 终态回放）
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.rp-title', { timeout: 25000 })
  await page.waitForFunction(() => document.querySelectorAll('.pt-facility').length > 0, null, { timeout: 20000 })
  log('page reload restored completed task and layers')

  if (errors.length) {
    throw new Error(`browser reported ${errors.length} error(s): ${errors.join(' ; ')}`)
  }
  log('ALL GOOD')
} catch (err) {
  try {
    await page.screenshot({ path: path.join(OUT, 'e2e-failure.png'), animations: 'disabled' })
    log('FAILURE URL:', page.url())
    log('FAILURE BODY:', (await page.locator('body').innerText()).slice(0, 1200).replace(/\n/g, ' | '))
  } catch {
    /* ignore */
  }
  console.error('[e2e] FAILED:', err)
  process.exitCode = 1
} finally {
  await browser.close()
}
