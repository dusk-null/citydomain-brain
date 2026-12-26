/**
 * 对话主入口 E2E（高德 JS API 2.0 + DeepSeek 规则/LLM + MOCK 分析数据）。
 * 覆盖：自然语言解析行政区 → 地图定位/区域确认卡 → 对话继续修改半径（LLM_PARSED）→ 确认后建任务
 *       → LLM_PARSED 来源保留 → 候选/What-if/数据质量/道路懒加载 → 返回工作台 → “改成只分析现状”
 *       → newFacilityCount=0 仅现状覆盖（不生成候选点/不跑 MCLP）→ 刷新后按任务恢复。
 * 运行：node scripts/e2e-mock.mjs（前后端已启动，frontend/.env 已配置 AMap JS Key）。
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const API = process.env.E2E_API_BASE || 'http://127.0.0.1:8000'
fs.mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const page = await context.newPage()
const errors = []
const log = (...parts) => console.log('[e2e]', ...parts)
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

async function shot(name) {
  await page.screenshot({ path: path.join(OUT, name), animations: 'disabled' })
}
async function api(pathname) {
  const resp = await fetch(`${API}/api/v1${pathname}`)
  if (!resp.ok) throw new Error(`API ${pathname} -> ${resp.status}: ${await resp.text()}`)
  return (await resp.json()).data
}
async function text(locator) {
  return (await locator.innerText()).replace(/\n/g, ' | ').trim()
}
const composer = page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]')
const sendBtn = page.locator('[data-testid="send-prompt"]')
const confirmCard = page.locator('[data-testid="region-confirm-card"]')
const clarifyCard = page.locator('[data-testid="agent-clarify-card"]')

async function waitMarkers() {
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 30000 })
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-candidate.picked').length > 0, null, { timeout: 30000 })
  await page.waitForFunction(
    () => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'),
    null,
    { timeout: 30000 },
  )
}

try {
  // 前端已移除数据模式选择器；MOCK E2E 通过拦截同源请求把下游 dataMode 固定为 MOCK（不改产品 UI）
  await page.route('**/api/v1/agent/chat/stream', async (route) => {
    const request = route.request()
    let body = null
    try {
      body = request.postDataJSON()
    } catch {
      /* non-JSON body */
    }
    if (body && typeof body === 'object') {
      await route.continue({ postData: JSON.stringify({ ...body, dataMode: 'MOCK' }) })
    } else {
      await route.continue()
    }
  })
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForFunction(() => document.querySelector('.amap-root')?.getAttribute('data-ready') === 'true', null, { timeout: 30000 })
  await page.waitForSelector('.composer-card', { timeout: 15000 })
  if ((await page.locator('.header-meta, .turn-audit, [data-testid="agent-turn-audit"], .precise-drawer, .drawer-body, .quick-chips, .mode-hint, .flow-hint, [data-testid="start-analysis"], select[aria-label="数据模式"], [data-testid="ctx-mode"], .context-bar, .ctx-chip').count()) !== 0) {
    throw new Error('页头状态徽标、本轮审计、精确设置、快捷提示、数据模式、输入区开始按钮/提示、上下文状态条应已移除')
  }
  log('workspace loaded (high-DPI AMap ready); removed UI includes context status bar; absent')
  await shot('01-workspace-initial.png')

  // 1) 对话主入口：一句话同时表达区域 + 需求，先解析定位，不直接创建任务
  const adminPrompt = '分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米'
  await composer.fill(adminPrompt)
  const t0 = Date.now()
  await sendBtn.click()
  await confirmCard.waitFor({ state: 'visible', timeout: 60000 })
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('region'), null, { timeout: 20000 })
  await page.waitForTimeout(700)
  if (!page.url().endsWith('/workspace')) throw new Error('解析后不应离开 /workspace，未确认前不得创建任务')
  const afterParse = await page.locator('.chat-list').innerText()
  for (const needle of ['深圳市南山区', '服务半径 800 米', '推荐新增药店 3 家']) {
    if (!afterParse.includes(needle)) throw new Error(`解析后对话回执缺少 ${needle}：${afterParse.slice(-500)}`)
  }
  const cardText = await text(confirmCard)
  if (!cardText.includes('待确认') || !cardText.includes('开始分析')) {
    throw new Error(`确认卡内容不完整：${cardText}`)
  }
  log(`admin prompt parsed in ${Date.now() - t0}ms; reply verified (context bar removed)`)
  log('agent reply tail:', (await page.locator('.chat-list').innerText()).slice(-220).replace(/\n/g, ' | '))
  await shot('02-conversation-region-confirmed.png')

  // 1b) 圈中/解析区域后，右键地图可取消选中（确认卡与地图区域图层消失）
  await page.locator('.amap-root').click({ button: 'right', position: { x: 650, y: 420 } })
  await confirmCard.waitFor({ state: 'detached', timeout: 8000 })
  await page.waitForFunction(() => !(document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('region'), null, { timeout: 8000 })
  log('right-click on map cleared the selected region and confirm card')

  // 重新解析区域，继续后续对话修改/建任务验证
  await composer.fill(adminPrompt)
  await sendBtn.click()
  await confirmCard.waitFor({ state: 'visible', timeout: 60000 })
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('region'), null, { timeout: 20000 })
  await page.waitForTimeout(500)

  // 2) 仅用自然语言继续修改服务半径（精确设置表单/抽屉已移除）
  const beforeRadiusEdit = await page.locator('.chat-list article.message:not(.typing-row)').count()
  await composer.fill('把服务半径改成 1000 米')
  await sendBtn.click()
  await page.waitForFunction(
    (n) => document.querySelectorAll('.chat-list article.message:not(.typing-row)').length >= n + 2 && !document.querySelector('.typing-row'),
    beforeRadiusEdit,
    { timeout: 60000 },
  )
  const afterEdit = await page.locator('.chat-list').innerText()
  if (!afterEdit.includes('服务半径 1000 米') || !afterEdit.includes('推荐新增药店 3 家')) throw new Error(`对话修改半径后回执错误：${afterEdit.slice(-500)}`)
  log('dialogue follow-up changed radius to 1000m (LLM_PARSED); region+count preserved (verified in reply)')
  await shot('03-dialogue-radius-updated.png')

  // 3) 前端不再提供数据模式选择；本 E2E 已通过请求拦截强制下游 MOCK（区域/意图解析仍为真实 DeepSeek + 高德）
  if (!page.url().endsWith('/workspace')) throw new Error('仅修改设置不应创建任务')
  await page.locator('[data-testid="confirm-start"]').click()
  await page.waitForURL(/\/tasks\/task_/, { timeout: 15000 })
  const firstTaskId = page.url().split('/').pop()
  log('confirmed → task created:', firstTaskId)
  await page.waitForSelector('.rp-title', { timeout: 60000 })
  await page.waitForSelector('.metric-card', { timeout: 15000 })
  await waitMarkers()
  await page.waitForTimeout(900)
  // 来源保留：服务半径与新增数量都来自对话解析 → LLM_PARSED
  const firstResult = await api(`/tasks/${firstTaskId}/result`)
  const countParam = firstResult.parameters.newFacilityCount
  const radiusParam = firstResult.parameters.serviceThresholdMeters
  if (countParam.source !== 'LLM_PARSED' || countParam.effectiveValue !== 3) throw new Error(`newFacilityCount 来源/值错误：${JSON.stringify(countParam)}`)
  if (radiusParam.source !== 'LLM_PARSED' || radiusParam.effectiveValue !== 1000) throw new Error(`serviceThresholdMeters 来源/值错误：${JSON.stringify(radiusParam)}`)
  if (firstResult.dataMode.effectiveDataMode !== 'MOCK') throw new Error('下游应生效 MOCK 数据模式')
  const domCounts = await page.evaluate(() => ({
    facilities: document.querySelectorAll('.cdb-amap-facility').length,
    candidates: document.querySelectorAll('.cdb-amap-candidate').length,
    picked: document.querySelectorAll('.cdb-amap-candidate.picked').length,
    layers: document.querySelector('.amap-root')?.getAttribute('data-rendered-layers'),
    aiBadge: document.querySelector('.explanation-card .badge')?.textContent?.trim(),
  }))
  log('result rendered:', JSON.stringify(domCounts))
  if (domCounts.picked < 1 || domCounts.facilities < 1 || !domCounts.layers?.includes('candidates')) throw new Error('AMap 结果图层/标记渲染不完整')
  log('parameter sources preserved: count=LLM_PARSED(3), radius=LLM_PARSED(1000)')
  await shot('04-result-summary.png')

  // 4) 候选点 + 详情
  await page.locator('.rp-tabs .tab').filter({ hasText: '候选点' }).click()
  await page.waitForSelector('.candidate-row', { timeout: 10000 })
  await page.locator('.candidate-row').first().click()
  await page.waitForSelector('.candidate-detail .cd-title', { timeout: 5000 })
  await page.waitForTimeout(400)
  log('candidate detail:', (await page.locator('.candidate-detail .cd-title').innerText()).trim())
  await shot('05-candidates.png')

  // 5) What-if / 数据与口径
  await page.locator('.rp-tabs .tab').filter({ hasText: '方案对比' }).click()
  await page.waitForSelector('.whatif-scenario', { timeout: 10000 })
  await page.waitForTimeout(400)
  log('whatif scenarios:', await page.locator('.whatif-scenario').count())
  await shot('06-whatif.png')
  await page.locator('.rp-tabs .tab').filter({ hasText: '数据与口径' }).click()
  await page.waitForSelector('.quality .dataset-item', { timeout: 10000 })
  await page.waitForTimeout(400)
  await shot('07-data-quality.png')

  // 6) 道路图层按需懒加载（AMap Polyline overlay）
  const roadRow = page.locator('.lc-row').filter({ hasText: '道路' })
  const roadResponse = page.waitForResponse((resp) => resp.url().includes('/layers/roads') && resp.status() === 200, { timeout: 20000 })
  await roadRow.locator('input[type=checkbox]').check()
  await roadResponse
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('roads'), null, { timeout: 30000 })
  await page.waitForTimeout(600)
  log('roads layer lazy-loaded by AMap engine')

  // 7) 返回工作台，用自然语言继续修改 → “改成只分析现状”（count=0，保留区域/半径）→ 再次确认后才创建新任务
  await page.locator('a.brand').click()
  await page.waitForURL(/\/workspace/, { timeout: 10000 })
  await confirmCard.waitFor({ state: 'visible', timeout: 10000 })
  const beforeOnlyCoverage = await page.locator('.chat-list article.message:not(.typing-row)').count()
  await composer.fill('改成只分析现状')
  await sendBtn.click()
  await page.waitForFunction(
    (n) => document.querySelectorAll('.chat-list article.message:not(.typing-row)').length >= n + 2 && !document.querySelector('.typing-row'),
    beforeOnlyCoverage,
    { timeout: 60000 },
  )
  const afterFollowUp = await page.locator('.chat-list').innerText()
  if (!afterFollowUp.includes('服务半径 1000 米') || !afterFollowUp.includes('深圳市南山区')) {
    throw new Error(`仅现状追问不应丢失已确认区域/半径：${afterFollowUp.slice(-500)}`)
  }
  if (!page.url().endsWith('/workspace')) throw new Error('仅改参数的追问不应自动创建任务')
  log('follow-up “改成只分析现状” parsed; reply verified (context bar removed)')
  await shot('08-followup-coverage-only.png')

  const result0 = await api(`/tasks/${firstTaskId}/candidates`)
  if (result0.items.length < 1) throw new Error('first task should have candidates')
  await page.locator('[data-testid="confirm-start"]').click()
  await page.waitForURL((url) => /\/tasks\/task_/.test(url.pathname) && url.pathname.split('/').pop() !== firstTaskId, { timeout: 15000 })
  const secondTaskId = page.url().split('/').pop()
  log('confirmed coverage-only → new task created:', secondTaskId)
  await page.waitForSelector('.rp-title', { timeout: 60000 })
  await page.waitForSelector('.metric-card', { timeout: 15000 })
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'), null, { timeout: 30000 })
  await page.waitForTimeout(1200)
  const secondResult = await api(`/tasks/${secondTaskId}/result`)
  const count0 = secondResult.parameters.newFacilityCount
  if (count0.effectiveValue !== 0 || count0.source !== 'LLM_PARSED') throw new Error(`仅现状 newFacilityCount 错误：${JSON.stringify(count0)}`)
  if (secondResult.parameters.serviceThresholdMeters.source !== 'LLM_PARSED' || secondResult.parameters.serviceThresholdMeters.effectiveValue !== 1000) {
    throw new Error('仅现状追问后对话解析半径来源/值丢失')
  }
  if (secondResult.optimization.status !== 'SKIPPED_COVERAGE_ONLY' || secondResult.optimization.selectionMethod !== 'NONE_COVERAGE_ONLY') {
    throw new Error(`仅现状优化状态错误：${JSON.stringify(secondResult.optimization)}`)
  }
  if ((secondResult.selectedCandidateIds ?? []).length !== 0 || (secondResult.evidence?.topCandidates ?? []).length !== 0) throw new Error('仅现状不应有推荐候选')
  const secondCandidates = await api(`/tasks/${secondTaskId}/candidates`)
  if (secondCandidates.items.length !== 0 || secondCandidates.selectionMethod !== 'NONE_COVERAGE_ONLY') throw new Error('仅现状候选列表应为空且标注 NONE_COVERAGE_ONLY')
  const secondLayers = await api(`/tasks/${secondTaskId}/layers`)
  const layerIds = secondLayers.items.map((item) => item.layerId)
  if (layerIds.includes('candidates') || layerIds.includes('candidate_service_areas')) throw new Error(`仅现状不应创建候选图层：${layerIds}`)
  if (!layerIds.includes('coverage') || !layerIds.includes('facilities')) throw new Error(`仅现状缺少覆盖/设施图层：${layerIds}`)
  if (layerIds.includes('demand_proxy') || layerIds.includes('walking_blind_spots') || layerIds.includes('walking_after_coverage')) throw new Error(`仅现状仍包含已移除图层：${layerIds}`)
  const zeroDom = await page.evaluate(() => ({
    facilities: document.querySelectorAll('.cdb-amap-facility').length,
    candidates: document.querySelectorAll('.cdb-amap-candidate').length,
    layers: document.querySelector('.amap-root')?.getAttribute('data-rendered-layers'),
    metricText: document.querySelector('.metric-summary')?.textContent?.replace(/\s+/g, ' ').slice(0, 500),
  }))
  if (zeroDom.candidates !== 0 || zeroDom.facilities < 1 || !zeroDom.layers?.includes('coverage')) throw new Error(`仅现状地图渲染异常：${JSON.stringify(zeroDom)}`)
  if (!zeroDom.metricText?.includes('未启用')) throw new Error(`仅现状指标卡未标注未启用：${zeroDom.metricText}`)
  log('coverage-only result:', JSON.stringify({ status: secondResult.optimization.status, layers: zeroDom.layers, metricText: zeroDom.metricText?.slice(0, 110) }))
  await shot('09-coverage-only-result.png')
  await page.locator('.rp-tabs .tab').filter({ hasText: '候选点' }).click()
  await page.waitForSelector('.sel-banner', { timeout: 10000 })
  await page.waitForTimeout(300)
  const candidateBanner = await text(page.locator('.candidate-list-wrap'))
  if (!candidateBanner.includes('未启用选址优化') || !candidateBanner.includes('未生成候选点')) throw new Error(`仅现状候选页说明不完整：${candidateBanner.slice(0, 200)}`)
  await shot('10-coverage-only-candidates.png')

  // 8) 刷新 /tasks/:id：从服务端权威状态恢复结果与底图标记/图层
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.amap-root, svg.map-svg', { timeout: 30000 })
  await page.waitForSelector('.rp-title', { timeout: 30000 })
  await page.waitForSelector('.metric-card', { timeout: 15000 })
  await page.waitForFunction(() => document.querySelectorAll('.cdb-amap-facility').length > 0, null, { timeout: 30000 })
  await page.waitForFunction(() => (document.querySelector('.amap-root')?.getAttribute('data-rendered-layers') ?? '').includes('coverage'), null, { timeout: 30000 })
  await page.waitForTimeout(600)
  if ((await page.locator('.cdb-amap-candidate').count()) !== 0) throw new Error('刷新恢复的仅现状任务不应有候选标记')
  log('page reload restored coverage-only task, AMap facilities/coverage layers without candidates')

  if (errors.length) throw new Error(errors.join(' ; '))
  log('ALL GOOD')
} catch (err) {
  console.error('[e2e] FAILED', err)
  try {
    await page.screenshot({ path: path.join(OUT, 'chat-e2e-failure.png'), animations: 'disabled' })
    console.error('[e2e] URL:', page.url())
    console.error('[e2e] BODY:', (await page.locator('body').innerText()).slice(0, 1200).replace(/\n/g, ' | '))
  } catch {
    /* ignore */
  }
  process.exitCode = 1
} finally {
  await browser.close()
}
