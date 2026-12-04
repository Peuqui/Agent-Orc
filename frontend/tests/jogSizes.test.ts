import assert from 'node:assert/strict'
import { test } from 'node:test'
import { JOG_ARROW_HEIGHT_PX, jogTrackWidth, jogTriangle } from '../src/jog/sizes.ts'

// The triangle sits in the middle of its pill only in whole pixels with even room on every side; a half pixel blurs
// it off the middle (Peuqui 04.12.2026: "beim unteren das Dreieck nicht genau in der Mitte").
for (const touchFirst of [true, false]) {
  test(`the arrow's triangle is centred in whole pixels (${touchFirst ? 'finger' : 'mouse'})`, () => {
    const track = jogTrackWidth(touchFirst)
    const triangle = jogTriangle(track)
    const inside = track - 2 // the pill's border
    assert.ok(Number.isInteger(triangle.width) && Number.isInteger(triangle.height))
    assert.equal((inside - triangle.width) % 2, 0)
    assert.equal((JOG_ARROW_HEIGHT_PX - 2 - triangle.height) % 2, 0)
  })
}

test('with a mouse only the track is narrower', () => {
  assert.ok(jogTrackWidth(false) < jogTrackWidth(true))
})
