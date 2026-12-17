/**
 * 对话区域分支 E2E（高德 JS API 2.0 + 真实 DeepSeek/高德 + MOCK 分析数据）：
 * A. 地址+半径：“在深圳大学附近 3 公里内分析药店覆盖” → 需求解析缺新增数量 → 对话内澄清卡
 *    → 只分析现状(0 家) → 输入“开始分析”确认 → 仅现状覆盖任务（保留 LLM_PARSED/APPLICATION_DEFAULT 来源）
 * B. 地图绘制：直接点地图左上矩形工具绘制 → 自动写回 regionStore + /agent/parse 回执“已锁定你绘制的区域”
 *    → 澄清卡只分析现状 → 确认卡开始 → GCJ02 绘制源经后端纠偏 → 仅现状覆盖任务
 * 运行：node scripts/e2e-chat-regions.mjs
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
fs.mkdirSync(OUT, { recursive: true })
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const log = (...parts) => console.log('[chat-regions]', ...parts)
const errors = []

async function api(pathname) {
  const resp = await fetch(`${API}/api/v1${pathname}`)
  if (!resp.ok) throw new Error(`API ${pathname} -> ${resp.status}: ${await resp.text()}`)
  return (await resp.json()).data
}

async function newPage(tag) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
  const page = await context.newPage()
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      errors.push(`[${tag}] console: ${msg.text()}`)
      log(tag, 'CONSOLE ERROR', msg.text())
    }
  })
  page.on('pageerror', (err) => {
    errors.push(`[${tag}] pageerror: ${String(err)}`)
    log(tag, 'PAGE ERROR', String(err))
  })
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => document.querySelector('.amap-root')?.getAttribute('data-ready') === 'true', null, { timeout: 30000 })
  await page.waitForSelector('.context-bar', { timeout: 15000 })
  return { context, page }
}

function helpers(page) {
  const composer = page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]')
  const sendBtn = page.locator('[data-testid="send-prompt"]')
  const confirmCard = page.locator('[data-testid="region-confirm-card"]')
  const clarifyCard = page.locator('[data-testid="agent-clarify-card"]')
  const startBtn = page.locator('[data-testid="confirm-start"]')
  const text = async (locator) => (await locator.innerText()).replace(/\n/g, ' | ').trim()
  return { composer, sendBtn, confirmCard, clarifyCard, startBtn, text }
}

try {
  // ------------------------------------------------------------ A. address + radius
  const a = await newPage('address')
  const pageA = a.page
  const A = helpers(pageA)
  await A.composer.fill('在深圳大学附近 3 公里内分析药店覆盖')
  await A.sendBtn.click()
  await A.confirmCard.waitFor({ state: 'visible', timeout: 60000 })
  await A.clarifyCard.waitFor({ state: 'visible', timeout: 15000 })
  await pageA.waitForTimeout(600)
  const chipsA = await A.text(pageA.locator('.context-bar'))
  if (!chipsA.includes('深圳大学') || !chipsA.includes('半径 800m') || !chipsA.includes('新增数量待补充')) {
    throw new Error(`地址+半径解析上下文异常：${chipsA}`)
  }
  if (!pageA.url().endsWith('/workspace')) throw new Error('地址解析不应直接创建任务')
  if (!(await A.startBtn.isDisabled())) throw new Error('缺新增数量时确认卡开始按钮应禁用')
  const clarifyTextA = await A.text(A.clarifyCard)
  if (!clarifyTextA.includes('需要补充')) throw new Error(`澄清卡未显示缺失参数原因：${clarifyTextA}`)
  if (!(await pageA.locator('[data-testid="clarify-coverage-only"]').isVisible())) throw new Error('澄清卡缺少“只分析现状（0 家）”快捷按钮')
  log('A address parsed (clarification pending):', chipsA)
  await pageA.screenshot({ path: path.join(OUT, '11-address-clarify.png'), animations: 'disabled' })

  await pageA.locator('[data-testid="clarify-coverage-only"]').click()
  await pageA.waitForFunction(() => !document.querySelector('[data-testid="agent-clarify-card"]'), null, { timeout: 5000 })
  await pageA.waitForFunction(() => document.querySelector('[data-testid="ctx-count"]')?.textContent?.includes('仅分析现状'), null, { timeout: 5000 })
  if (await A.startBtn.isDisabled()) throw new Error('补充澄清后开始按钮仍禁用')
  const chatAfterAnswer = await pageA.locator('.chat-list').innerText()
  if (!chatAfterAnswer.includes('参数已补充完整')) throw new Error('补充澄清后对话未回执')
  log('A clarification answered via card → count USER_EXPLICIT=0; confirm enabled')
  await pageA.screenshot({ path: path.join(OUT, '12-address-clarification-confirmed.png'), animations: 'disabled' })

  // 用自然语言“开始分析”确认（而不是点按钮）→ 才创建任务
  await A.composer.fill('开始分析')
  await A.sendBtn.click()
  await pageA.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  const taskA = pageA.url().split('/').pop()
  log('A “开始分析” confirmed → task created:', taskA)
  await pageA.waitForSelector('.rp-title', { timeout: 60000 })
  await pageA.waitForSelector('.metric-card', { timeout: 15000 })
  await pageA.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 30000 })
  await pageA.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'), null, { timeout: 30000 })
  await pageA.waitForTimeout(900)
  const resultA = await api(`/tasks/${taskA}/result`)
  if (resultA.region.regionType !== 'ADDRESS_BUFFER') throw new Error(`区域类型应为 ADDRESS_BUFFER：${resultA.region.regionType}`)
  if (resultA.region.radiusMeters !== 3000) throw new Error(`地址区域半径应为 3000m：${resultA.region.radiusMeters}`)
  const countA = resultA.parameters.newFacilityCount
  const radiusA = resultA.parameters.serviceThresholdMeters
  if (countA.effectiveValue !== 0 || countA.source !== 'USER_EXPLICIT') throw new Error(`澄清卡补充的 count 来源/值错误：${JSON.stringify(countA)}`)
  if (radiusA.source !== 'APPLICATION_DEFAULT' || radiusA.effectiveValue !== 800) throw new Error(`未提服务半径应为默认 800 APPLICATION_DEFAULT：${JSON.stringify(radiusA)}`)
  if (resultA.optimization.status !== 'SKIPPED_COVERAGE_ONLY') throw new Error('地址仅现状任务应跳过组合优化')
  if ((await pageA.locator('.cdb-amap-candidate').count()) !== 0) throw new Error('仅现状任务地图不应有候选标记')
  const layersA = await pageA.locator('.amap-root').getAttribute('data-rendered-layers')
  if (layersA?.includes('candidates')) throw new Error(`仅现状任务不应有 candidates 图层：${layersA}`)
  log('A coverage-only ADDRESS_BUFFER result OK:', JSON.stringify({ count: countA, radius: radiusA, layers: layersA }))
  await pageA.screenshot({ path: path.join(OUT, '13-address-coverage-only-result.png'), animations: 'disabled' })
  await a.context.close()

  // ------------------------------------------------------------ B. map drawing → auto sync → confirm
  const b = await newPage('drawing')
  const pageB = b.page
  const B = helpers(pageB)
  await pageB.getByRole('button', { name: '矩形', exact: true }).click()
  await pageB.waitForTimeout(1000)
  const box = await pageB.locator('.amap-container').boundingBox()
  if (!box) throw new Error('amap container no bbox')
  const x1 = box.x + box.width * 0.38
  const y1 = box.y + box.height * 0.38
  const x2 = box.x + box.width * 0.63
  const y2 = box.y + box.height * 0.63
  await pageB.mouse.move(x1, y1)
  await pageB.mouse.down()
  await pageB.mouse.move(x2, y2, { steps: 12 })
  await pageB.mouse.up()
  await B.confirmCard.waitFor({ state: 'visible', timeout: 30000 })
  await B.clarifyCard.waitFor({ state: 'visible', timeout: 15000 })
  await pageB.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('region'), null, { timeout: 15000 })
  await pageB.waitForTimeout(700)
  const chipsB = await B.text(pageB.locator('.context-bar'))
  if (!chipsB.includes('地图绘制') || !chipsB.includes('新增数量待补充')) throw new Error(`绘制后上下文异常：${chipsB}`)
  const chatB = await pageB.locator('.chat-list').innerText()
  if (!chatB.includes('已锁定你绘制的区域') || !chatB.includes('顶点')) throw new Error('绘制完成后对话未回执“已锁定你绘制的区域（面积/顶点数）”')
  if (!pageB.url().endsWith('/workspace')) throw new Error('绘制区域后不应直接创建任务')
  log('B drawing auto-synced to conversation; context:', chipsB)
  await pageB.screenshot({ path: path.join(OUT, '14-drawing-auto-sync.png'), animations: 'disabled' })

  await pageB.locator('[data-testid="clarify-coverage-only"]').click()
  await pageB.waitForFunction(() => !document.querySelector('[data-testid="agent-clarify-card"]'), null, { timeout: 5000 })
  if (await B.startBtn.isDisabled()) throw new Error('绘制区域补充澄清后开始按钮仍禁用')
  await B.startBtn.click()
  await pageB.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  const taskB = pageB.url().split('/').pop()
  log('B drawing coverage-only confirmed → task created:', taskB)
  await pageB.waitForSelector('.rp-title', { timeout: 60000 })
  await pageB.waitForSelector('.metric-card', { timeout: 15000 })
  await pageB.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 30000 })
  await pageB.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'), null, { timeout: 30000 })
  await pageB.waitForTimeout(900)
  const resultB = await api(`/tasks/${taskB}/result`)
  if (resultB.region.regionType !== 'USER_DRAWING') throw new Error(`绘制任务区域类型错误：${resultB.region.regionType}`)
  if (resultB.region.sourceCoordinateSystem !== 'GCJ02') throw new Error(`高德 MouseTool 绘制源应为 GCJ02：${resultB.region.sourceCoordinateSystem}`)
  if (!(resultB.region.transformationApplied ?? []).some((item) => String(item).includes('GCJ02->WGS84'))) throw new Error('绘制区域缺少 GCJ02->WGS84 专用纠偏链')
  if (resultB.region.coordinateSystem !== 'WGS84') throw new Error('内部坐标应为 WGS84')
  if (resultB.parameters.newFacilityCount.effectiveValue !== 0 || resultB.parameters.newFacilityCount.source !== 'USER_EXPLICIT') throw new Error('绘制流程澄清补充 count 来源错误')
  if (resultB.optimization.status !== 'SKIPPED_COVERAGE_ONLY') throw new Error('绘制仅现状任务应跳过组合优化')
  const layersB = await pageB.locator('.amap-root').getAttribute('data-rendered-layers')
  if (layersB?.includes('candidates')) throw new Error(`绘制仅现状任务不应有 candidates 图层：${layersB}`)
  log('B drawing GCJ02→WGS84 + coverage-only result OK:', JSON.stringify({ areaKm2: resultB.region.areaSquareMeters / 1e6, layers: layersB }))
  await pageB.screenshot({ path: path.join(OUT, '15-drawing-coverage-only-result.png'), animations: 'disabled' })
  await b.context.close()

  // ------------------------------------------------------------ C. 精确设置抽屉手动选择区域 → 自动同步进对话
  const c = await newPage('precise')
  const pageC = c.page
  const C = helpers(pageC)
  await pageC.locator('[data-testid="precise-toggle"]').click()
  await pageC.waitForSelector('.drawer-body', { timeout: 5000 })
  await pageC.locator('.region-tabs .tab').filter({ hasText: '地址+半径' }).click()
  const addressInput = pageC.locator('.region-body input[placeholder="例如：深圳大学"]')
  await addressInput.fill('深圳大学')
  const radiusInput = pageC.locator('.region-body .radius-field input')
  await radiusInput.fill('1200')
  await pageC.getByRole('button', { name: /解析地址缓冲区/ }).click()
  await C.confirmCard.waitFor({ state: 'visible', timeout: 60000 })
  await pageC.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('region'), null, { timeout: 20000 })
  await pageC.waitForTimeout(800)
  const chipsC = await C.text(pageC.locator('.context-bar'))
  if (!chipsC.includes('深圳大学') || !chipsC.includes('地址 + 半径') || !chipsC.includes('半径 800m')) {
    throw new Error(`精确设置选择区域后上下文未更新：${chipsC}`)
  }
  const chatC = await pageC.locator('.chat-list').innerText()
  if (!chatC.includes('已解析区域') || !chatC.includes('已在地图上定位该区域')) throw new Error('精确设置选区域后对话未回执')
  if (!pageC.url().endsWith('/workspace')) throw new Error('精确设置选区域不应自动创建任务')
  log('C precise-settings address selection auto-synced into conversation; context:', chipsC)
  await pageC.screenshot({ path: path.join(OUT, '16-precise-region-sync.png'), animations: 'disabled' })
  await c.context.close()

  if (errors.length) throw new Error(errors.join(' ; '))
  log('ALL GOOD')
} catch (err) {
  console.error('[chat-regions] FAILED', err)
  process.exitCode = 1
} finally {
  await browser.close()
}
