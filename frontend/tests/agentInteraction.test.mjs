import test from 'node:test'
import assert from 'node:assert/strict'

import { buildParameterUpdateMessage, isConfirmationFailureCode } from '../src/utils/agentInteraction.ts'

test('clarification card answers serialize to deterministic draft update messages', () => {
  assert.deepEqual(buildParameterUpdateMessage({ serviceThresholdMeters: 800 }), ['服务半径改成800米'])
  assert.deepEqual(buildParameterUpdateMessage({ newFacilityCount: 0 }), ['新增数量改成0家'])
  assert.deepEqual(buildParameterUpdateMessage({ newFacilityCount: 3, serviceThresholdMeters: 1000 }), [
    '新增数量改成3家',
    '服务半径改成1000米',
  ])
  assert.deepEqual(buildParameterUpdateMessage({ newFacilityCount: '', serviceThresholdMeters: null }), [])
})

test('only CONFIRMATION_* failures invalidate the local confirmation readiness', () => {
  assert.equal(isConfirmationFailureCode('CONFIRMATION_STALE'), true)
  assert.equal(isConfirmationFailureCode('CONFIRMATION_EXPIRED'), true)
  assert.equal(isConfirmationFailureCode('CONFIRMATION_INVALID'), true)
  assert.equal(isConfirmationFailureCode('AGENT_EXECUTION_FAILED'), false)
  assert.equal(isConfirmationFailureCode(undefined), false)
})
