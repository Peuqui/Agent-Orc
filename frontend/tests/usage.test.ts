import assert from 'node:assert/strict'
import { test } from 'node:test'
import { elapsedPercent } from '../src/usage.ts'

const NOW = 1_000_000

test('the time over is counted from the end of the window', () => {
  assert.equal(elapsedPercent('five_hour', NOW + 3600, NOW), 80)
  assert.equal(elapsedPercent('seven_day', NOW + 86400, NOW), undefined)
  assert.equal(elapsedPercent('five_hour', NOW - 60, NOW), 100)
})
