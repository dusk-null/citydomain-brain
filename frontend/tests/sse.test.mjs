import assert from 'node:assert/strict'
import { test } from 'node:test'

import { parseSseBuffer } from '../src/utils/sse.ts'

test('parses multiple SSE events with id/event/data and ignores keepalive comments', () => {
  const text = ': keepalive\n\nid: evt_1\nevent: task_started\ndata: {"eventId":"evt_1","eventType":"task_started"}\n\nid: evt_2\nevent: task_completed\ndata: {"eventId":"evt_2"}\n\n'
  const { events, rest } = parseSseBuffer(text)
  assert.equal(rest, '')
  assert.equal(events.length, 2)
  assert.deepEqual(events[0], {
    id: 'evt_1',
    event: 'task_started',
    data: '{"eventId":"evt_1","eventType":"task_started"}',
  })
  assert.equal(events[1].id, 'evt_2')
  assert.equal(events[1].event, 'task_completed')
  assert.deepEqual(JSON.parse(events[1].data), { eventId: 'evt_2' })
})

test('keeps incomplete buffered block in rest and parses after next chunk arrives', () => {
  const first = parseSseBuffer('id: evt_1\nevent: task_started\ndata: {"half":')
  assert.equal(first.events.length, 0)
  assert.match(first.rest, /evt_1/)
  const second = parseSseBuffer(`${first.rest}true}\n\nid: evt_2\nevent: task_completed\ndata: {}\n\n`)
  assert.equal(second.events.length, 2)
  assert.equal(second.events[0].data, '{"half":true}')
  assert.equal(second.events[1].id, 'evt_2')
  assert.equal(second.rest, '')
})

test('supports CRLF, multiline data and unknown event names without throwing', () => {
  const text = 'id: evt_unknown\r\nevent: future_event_type\r\ndata: line1\r\ndata: line2\r\n\r\n'
  const { events } = parseSseBuffer(text)
  assert.equal(events.length, 1)
  assert.equal(events[0].event, 'future_event_type')
  assert.equal(events[0].data, 'line1\nline2')
  assert.equal(JSON.parse('{"a": 1}').a, 1)
})

test('blocks without data lines or only comments are ignored', () => {
  const { events, rest } = parseSseBuffer(': ping\n\nid: evt_only_id\n\n: comment\ndata: \n\n')
  assert.equal(events.length, 1) // data: 空值视为 data 字段（空字符串）
  assert.equal(events[0].data, '')
  assert.equal(rest, '')
})

test('event ids can be deduplicated by consumers via eventId', () => {
  const raw = 'id: evt_same\nevent: task_started\ndata: {"eventId":"evt_same","eventType":"task_started"}\n\n'
  const parsed = parseSseBuffer(raw + raw)
  assert.equal(parsed.events.length, 2)
  const seen = new Set()
  for (const evt of parsed.events) seen.add(evt.id)
  assert.equal(seen.size, 1)
  assert.equal(seen.has('evt_same'), true)
})
