/**
 * Deterministic E2E runner: starts an isolated backend (LLM/tool-loop disabled, MOCK,
 * in-memory session/task store) and an isolated Vite dev server, then runs the Playwright
 * interaction-quality scenario. No real LLM or AMap requests are made; no user dev server
 * is replaced or stopped.
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import net from 'node:net'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const here = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(here, '..')
const backendDir = path.resolve(frontendDir, '..', 'backend')
const venvPython = process.platform === 'win32'
  ? path.join(backendDir, '.venv', 'Scripts', 'python.exe')
  : path.join(backendDir, '.venv', 'bin', 'python')
const python = process.env.E2E_PYTHON || (existsSync(venvPython) ? venvPython : (process.platform === 'win32' ? 'python' : 'python3'))
const viteBin = path.join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js')
if (python.includes(path.sep) && !existsSync(python)) throw new Error(`E2E python not found: ${python}`)
if (!existsSync(viteBin)) throw new Error(`Vite not found: ${viteBin}`)

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.unref()
    server.on('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      server.close(() => resolve(address.port))
    })
  })
}

const backendPort = await freePort()
const frontendPort = await freePort()
const backendUrl = `http://127.0.0.1:${backendPort}`
const frontendUrl = `http://127.0.0.1:${frontendPort}`
const children = []
function start(command, args, options) {
  const child = spawn(command, args, { ...options, stdio: ['ignore', 'ignore', 'pipe'] })
  let stderr = ''
  child.stderr.on('data', (chunk) => { stderr += chunk.toString() })
  children.push({ child, stderr: () => stderr })
  return child
}
function stopAll() {
  for (const { child } of children) {
    if (!child.pid || child.exitCode !== null) continue
    if (process.platform === 'win32') {
      try { spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore' }) } catch { /* ignore */ }
    } else {
      try { child.kill('SIGTERM') } catch { /* ignore */ }
    }
  }
}
process.on('exit', stopAll)
process.on('SIGINT', () => { stopAll(); process.exit(130) })

async function waitUrl(url, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(1500) })
      if (response.ok) return
    } catch { /* retry */ }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  throw new Error(`Timed out waiting for ${url}`)
}

try {
  start(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(backendPort)], {
    cwd: backendDir,
    env: {
      ...process.env,
      PYTHONUTF8: '1',
      APP_ENV: 'test',
      LOG_LEVEL: 'WARNING',
      AGENT_LLM_ENABLED: 'false',
      AGENT_LOOP_ENABLED: 'false',
      AGENT_EXPLANATION_ENABLED: 'false',
      DEEPSEEK_API_KEY: '',
      AMAP_WEB_SERVICE_KEY: '',
      OSM_ENABLED: 'false',
      OSM_ONLINE_FALLBACK_ENABLED: 'false',
      NETWORK_DIAGNOSTICS_ENABLED: 'false',
      DATABASE_URL: 'memory://',
      TASK_MAX_WORKERS: '1',
      RATE_LIMIT_PER_MINUTE: '0',
      SSE_POLL_INTERVAL_SECONDS: '0.02',
      SSE_HEARTBEAT_SECONDS: '1',
    },
  })
  start(process.execPath, [viteBin, '--host', '127.0.0.1', '--port', String(frontendPort), '--strictPort'], {
    cwd: frontendDir,
    env: { ...process.env, VITE_API_PROXY_TARGET: backendUrl, VITE_DEFAULT_DATA_MODE: 'MOCK' },
  })
  await waitUrl(`${backendUrl}/health`)
  await waitUrl(`${frontendUrl}/workspace`)
  const exitCode = await new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [path.join(frontendDir, 'e2e', 'interaction-quality.mjs')], {
      cwd: frontendDir,
      stdio: 'inherit',
      env: { ...process.env, E2E_BASE_URL: frontendUrl, E2E_API_URL: backendUrl },
    })
    child.on('error', reject)
    child.on('exit', (code) => resolve(code ?? 1))
  })
  if (exitCode !== 0) {
    for (const { child, stderr } of children) {
      if (child.exitCode !== null && stderr().trim()) console.error(stderr())
    }
  }
  stopAll()
  process.exitCode = exitCode
} catch (error) {
  for (const { stderr } of children) if (stderr().trim()) console.error(stderr())
  console.error(error)
  stopAll()
  process.exitCode = 1
}
