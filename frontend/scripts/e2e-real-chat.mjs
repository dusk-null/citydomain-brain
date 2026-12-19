/**
 * 对话式 REAL 端到端验证（真实 DeepSeek + 高德 Web 服务 + 本地 OSM PBF + REAL 数据模式）。
 * 仅用于本机有真实 Key/OSM 文件时的手工验收；与 e2e-mock.mjs 一样不随 npm test 自动运行。
 * 运行：node scripts/e2e-real-chat.mjs
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const API = process.env.E2E_API_BASE || 'http://127.0.0.1:8000'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const PROMPT = process.env.E2E_REAL_PROMPT || '在深圳大学附近 3 公里内分析药店覆盖，推荐 2 家，服务半径 500 米'
fs.mkdirSync(OUT, { recursive: true })
const log = (...parts) => console.log('[real-chat]', ...parts)
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const page = await context.newPage()
const errors = []
page.on('console', (msg) => {
  if (msg.type() === 'error') {
    errors.push(msg.text())
    log('CONSOLE ERROR', msg.text())
  }
})
page.on('pageerror', (err) => {
  errors.push(String(err))
  log('PAGE ERROR', String(err))
})

try {
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => document.querySelector('.amap-root')?.getAttribute('data-ready') === 'true', null, { timeout: 30000 })
  await page.waitForSelector('textarea[aria-label="用自然语言描述区域和分析需求"]', { timeout: 15000 })
  if ((await page.locator('select[aria-label="数据模式"], .quick-chips, .mode-hint, .flow-hint, [data-testid="start-analysis"], .context-bar, .ctx-chip').count()) !== 0) {
    throw new Error('数据模式选择器、快捷提示、提示文案、输入区开始按钮与上下文状态条应已移除')
  }
  await page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]').fill(PROMPT)
  await page.locator('[data-testid="send-prompt"]').click()
  await page.waitForSelector('[data-testid="region-confirm-card"]', { timeout: 60000 })
  await page.waitForTimeout(700)
  const draftReply = await page.locator('.chat-list').innerText()
  log('confirmed draft reply:', draftReply.slice(-300).replace(/\n/g, ' | '))
  if (!draftReply.includes('深圳大学') || !draftReply.includes('服务半径 500 米') || !draftReply.includes('推荐新增药店 2 家')) {
    throw new Error(`REAL 解析回复异常：${draftReply.slice(-500)}`)
  }
  if (!page.url().endsWith('/workspace')) throw new Error('解析未确认前不应创建任务')
  await page.screenshot({ path: path.join(OUT, '17-real-confirm.png'), animations: 'disabled' })

  await page.locator('[data-testid="confirm-start"]').click()
  await page.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  const taskId = page.url().split('/').pop()
  log('task created:', taskId)
  await page.waitForSelector('.rp-title', { timeout: 180000 })
  await page.waitForSelector('.metric-card', { timeout: 20000 })
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 40000 })
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-candidate.picked').length > 0, null, { timeout: 40000 })
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'), null, { timeout: 40000 })
  await page.waitForTimeout(1200)

  const resp = await fetch(`${API}/api/v1/tasks/${taskId}/result`)
  if (!resp.ok) throw new Error(`result HTTP ${resp.status}: ${await resp.text()}`)
  const result = (await resp.json()).data
  if (result.dataMode.effectiveDataMode !== 'REAL') throw new Error(`REAL 任务生效模式错误：${result.dataMode.effectiveDataMode}`)
  if (result.parameters.newFacilityCount.source !== 'LLM_PARSED' || result.parameters.newFacilityCount.effectiveValue !== 2) throw new Error('REAL newFacilityCount 来源/值错误')
  if (result.parameters.serviceThresholdMeters.source !== 'LLM_PARSED' || result.parameters.serviceThresholdMeters.effectiveValue !== 500) throw new Error('REAL 服务半径来源/值错误')
  if (!result.optimization.hasSolution) throw new Error(`REAL 优化未得到解：${result.optimization.status}`)
  const counts = await page.evaluate(() => ({
    facilities: document.querySelectorAll('.cdb-amap-facility').length,
    candidates: document.querySelectorAll('.cdb-amap-candidate').length,
    picked: document.querySelectorAll('.cdb-amap-candidate.picked').length,
    layers: document.querySelector('.amap-root')?.getAttribute('data-rendered-layers'),
    badges: Array.from(document.querySelectorAll('.rp-title-row .badge')).map((b) => b.textContent?.trim()),
  }))
  log('REAL result:', JSON.stringify({ status: result.optimization.status, selected: result.selectedCandidateIds, regionType: result.region.regionType, areaKm2: result.region.areaSquareMeters / 1e6, coverage: result.metrics.coverage.areaCoverageRatio, counts }))
  await page.screenshot({ path: path.join(OUT, '18-real-analysis-chat.png'), animations: 'disabled' })
  if (errors.length) throw new Error(errors.join(' ; '))
  log('ALL GOOD — task', taskId)
  console.log('[real-chat] TASK_ID=' + taskId)
} catch (err) {
  console.error('[real-chat] FAILED', err)
  try {
    await page.screenshot({ path: path.join(OUT, 'real-chat-failure.png'), animations: 'disabled' })
    console.error('[real-chat] URL:', page.url())
    console.error('[real-chat] BODY:', (await page.locator('body').innerText()).slice(0, 1200).replace(/\n/g, ' | '))
  } catch {
    /* ignore */
  }
  process.exitCode = 1
} finally {
  await browser.close()
}
