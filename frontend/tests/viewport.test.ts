import assert from 'node:assert/strict'
import { test } from 'node:test'
import { viewportContent } from '../src/viewport.ts'

const ORIGINAL = 'width=device-width, initial-scale=1.0, viewport-fit=cover'

test('100 % leaves the page as it is', () => {
  assert.equal(viewportContent(ORIGINAL, 100, 600), ORIGINAL)
})

test('a smaller display size lays the page out wider and scales it to the screen', () => {
  assert.equal(viewportContent(ORIGINAL, 75, 600), 'width=800, initial-scale=0.750, minimum-scale=0.750, maximum-scale=0.750, viewport-fit=cover')
})

test('a larger display size lays the page out narrower', () => {
  assert.equal(viewportContent(ORIGINAL, 120, 600), 'width=500, initial-scale=1.200, minimum-scale=1.200, maximum-scale=1.200, viewport-fit=cover')
})
