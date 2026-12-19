/**
 * 阶段 18：LLM 对话入口回归——问“你是谁”/“那你能做什么”应自然回复，不能变成区域解析失败。
 * 前置：后端有可用 DeepSeek Key（agent_llm_enabled=true）；不创建任务/不修改草稿。
 */
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const log = (...parts) => console.log('[chat-dialog]', ...parts)
const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, locale: 'zh-CN' })
const errors = []
page.on('console', (msg) => { if (msg.type() === 'error') errors.push(`console: ${msg.text()}`) })
page.on('pageerror', (err) => errors.push(`pageerror: ${String(err)}`))
try {
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.composer-card', { timeout: 30000 })
  if ((await page.locator('.context-bar, .ctx-chip').count()) !== 0) throw new Error('上下文状态条应已移除')
  const input = page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]')
  const chat = page.locator('.chat-list')
  const send = async (text) => {
    const before = await chat.locator('article.message:not(.typing-row)').count()
    await input.fill(text)
    await input.press('Enter')
    await page.waitForFunction(
      (n) => document.querySelectorAll('.chat-list article.message:not(.typing-row)').length >= n + 2 && !document.querySelector('.typing-row'),
      before,
      { timeout: 30000 },
    )
    await page.waitForTimeout(350)
  }
  await send('你是谁')
  let text = await chat.innerText()
  if (!text.includes('城域智脑') || (await page.locator('[data-testid="agent-clarify-card"]').count()) > 0) {
    throw new Error(`“你是谁”没有自然回复或出现了澄清卡：${text.slice(-500)}`)
  }
  if (!page.url().endsWith('/workspace')) throw new Error('“你是谁”不应创建任务/跳转')
  log('你是谁 → 自然 LLM 回复 OK')
  await send('那你能做什么')
  text = await chat.innerText()
  if (!text.includes('药店') || !text.includes('分析') || (await page.locator('[data-testid="agent-clarify-card"]').count()) > 0) {
    throw new Error(`“那你能做什么”没有正常对话回复：${text.slice(-500)}`)
  }
  if ((await page.locator('.error-box').count()) !== 0) throw new Error('闲聊后不应出现区域解析失败提示')
  if (errors.length) throw new Error(errors.join(' ; '))
  await page.screenshot({ path: path.join(OUT, '25-chat-identity-capabilities.png'), animations: 'disabled' })
  log('ALL GOOD — “你是谁/那你能做什么”由 LLM 自然回答，未触发区域解析、澄清卡或任务')
} catch (err) {
  console.error('[chat-dialog] FAILED', err)
  process.exitCode = 1
} finally {
  await browser.close()
}
