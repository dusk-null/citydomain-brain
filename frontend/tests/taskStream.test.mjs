import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import {
  buildTaskStreamHeaders,
  isAuthFailureCode,
  registerTaskEvent,
  shouldReconnectTaskStream,
} from '../src/utils/taskStream.ts'

test('task event stream merges REST auth headers without duplicating token lookup', () => {
  const headers = buildTaskStreamHeaders({ Authorization: 'Bearer read-token' })
  assert.deepEqual(headers, { Accept: 'text/event-stream', Authorization: 'Bearer read-token' })

  const storeSource = readFileSync(new URL('../src/stores/task.ts', import.meta.url), 'utf8')
  assert.match(storeSource, /headers:\s*buildTaskStreamHeaders\(apiAuthHeaders\(\)\)/)
  assert.match(storeSource, /import \{[^}]*apiAuthHeaders[^}]*\} from '@\/api\/http'/)
})

test('auth errors are terminal and network errors remain reconnectable', () => {
  for (const code of ['AUTH_REQUIRED', 'AUTH_INVALID', 'FORBIDDEN', 'FORBIDDEN_ROLE', 'HTTP_401', 'HTTP_403']) {
    assert.equal(isAuthFailureCode(code), true, code)
    assert.equal(shouldReconnectTaskStream(code), false, code)
  }
  assert.equal(isAuthFailureCode('NETWORK_ERROR'), false)
  assert.equal(shouldReconnectTaskStream('NETWORK_ERROR'), true)
  assert.equal(shouldReconnectTaskStream('HTTP_503'), true)
  assert.equal(shouldReconnectTaskStream('TASK_NOT_FOUND'), false)

  const storeSource = readFileSync(new URL('../src/stores/task.ts', import.meta.url), 'utf8')
  assert.match(storeSource, /function stopForAuthFailure\(/)
  assert.match(storeSource, /if \(!registerTaskEvent\(seenEventIds, envelope\.eventId\)\) return/)
  // 终态必须从服务端拉取权威 task/result，而不是由 SSE 文本直接宣布结果内容。
  assert.match(storeSource, /async function finalizeFromServer\(/)
})

test('event ids already processed before a reconnect are ignored', () => {
  const seen = new Set()
  assert.equal(registerTaskEvent(seen, 'evt_1'), true)
  assert.equal(registerTaskEvent(seen, 'evt_2'), true)
  assert.equal(registerTaskEvent(seen, 'evt_1'), false)
  assert.equal(seen.size, 2)
})
