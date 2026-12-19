import assert from 'node:assert/strict'
import { test } from 'node:test'
import { elapsedPercent, paceSplit } from '../src/usage.ts'

const NOW = 1_000_000

test('the time over is counted from the end of the window', () => {
  assert.equal(elapsedPercent('five_hour', NOW + 3600, NOW), 80)
  assert.equal(elapsedPercent('seven_day', NOW + 7 * 86400, NOW), 0)
  assert.equal(elapsedPercent('five_hour', NOW - 60, NOW), 100)
  assert.equal(elapsedPercent('something_else', NOW + 60, NOW), undefined)
})

test('a usage is split where time is', () => {
  assert.deepEqual(paceSplit(100, 70), { within: 70, ahead: 30 })
  assert.deepEqual(paceSplit(40, 70), { within: 40, ahead: 0 })
})
