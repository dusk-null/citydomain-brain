/**
 * 回归：在对话主入口输入 hello 并按 Enter（不是点击发送）应得到友好回复，而非无响应/长澄清。
 * 前置：前后端已启动（node scripts/e2e-hello.mjs）。
 */
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { chromium } from 'playwright-core'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'
const CHROME = process.env.E2E_CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const OUT = process.env.E2E_SCREENSHOT_DIR || path.resolve(__dirname, '../../docs/screenshots')

const browser = await chromium.launch({ executablePath: CHROME, headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, locale: 'zh-CN' })
const errors = []
page.on('console', (msg) => { if (msg.type() === 'error') errors.push(`console: ${msg.text()}`) })
page.on('pageerror', (err) => errors.push(`pageerror: ${String(err)}`))
try {
  await page.goto(`${BASE}/workspace`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.composer-card', { timeout: 30000 })
  if ((await page.locator('.context-bar, .ctx-chip').count()) !== 0) throw new Error('上下文状态条应已移除')
  const input = page.locator('textarea[aria-label="用自然语言描述区域和分析需求"]')
  await input.fill('hello')
  await input.press('Enter')
  await page.waitForFunction(
    () => (document.querySelector('.chat-list')?.textContent ?? '').includes('可以帮你做药店选址与覆盖分析'),
    null,
    { timeout: 30000 },
  )
  await page.waitForFunction(() => !document.querySelector('.typing-row'), null, { timeout: 15000 })
  const list = (await page.locator('.chat-list').innerText()).replace(/\n+/g, ' | ')
  if (!list.includes('城域智脑') || !list.includes('hello')) throw new Error('hello 回复未显示')
  if (list.includes('还需要补充')) throw new Error('hello 不应触发参数澄清')
  if (!page.url().endsWith('/workspace')) throw new Error('hello 不应创建任务/离开工作台')
  if ((await input.inputValue()).trim() !== '') throw new Error('发送后输入框应清空')
  if (errors.length) throw new Error(errors.join(' ; '))
  await page.waitForTimeout(300)
  await page.screenshot({ path: path.join(OUT, '20-hello-response.png'), animations: 'disabled' })
  console.log('[hello-e2e] reply:', list.slice(-650))
  console.log('[hello-e2e] ALL GOOD (Enter 发送 + 友好寒暄回答 + 未创建任务)')
} finally {
  await browser.close()
}
