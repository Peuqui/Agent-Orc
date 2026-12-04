import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ref } from 'vue'
import { DEAD_ZONE_PX, MAX_LINES_PER_SECOND, jogSpeed, useJog } from '../src/jog/useJog.ts'

const REACH = 100

test('a pull inside the dead zone does not move anything', () => {
  assert.equal(jogSpeed(0, REACH), 0)
  assert.equal(jogSpeed(DEAD_ZONE_PX, REACH), 0)
  assert.equal(jogSpeed(-DEAD_ZONE_PX, REACH), 0)
})

test('the speed grows cubically and reaches the top speed at the end of the track', () => {
  assert.equal(jogSpeed(REACH, REACH), MAX_LINES_PER_SECOND)
  const halfWay = DEAD_ZONE_PX + (REACH - DEAD_ZONE_PX) / 2
  assert.equal(jogSpeed(halfWay, REACH), MAX_LINES_PER_SECOND / 8)
})

test('up is negative (older output), down is positive', () => {
  assert.equal(jogSpeed(-REACH, REACH), -MAX_LINES_PER_SECOND)
  assert.ok(jogSpeed(50, REACH) > 0 && jogSpeed(-50, REACH) < 0)
})

test('a track no higher than the dead zone does not move anything', () => {
  assert.equal(jogSpeed(10, DEAD_ZONE_PX), 0)
})

// A frame loop by hand: each call of `tick(ms)` runs the callback the jog asked for, `ms` after the one before.
function withFrames(): { tick: (milliseconds: number) => void; pendingFrames: () => number } {
  let callback: FrameRequestCallback | null = null
  let now = 0
  const globals = globalThis as unknown as Record<string, unknown>
  globals.requestAnimationFrame = (next: FrameRequestCallback) => ((callback = next), 1)
  globals.cancelAnimationFrame = () => {
    callback = null
  }
  globals.performance = { now: () => now }
  return {
    tick: (milliseconds) => {
      now += milliseconds
      const run = callback
      callback = null
      run?.(now)
    },
    pendingFrames: () => (callback === null ? 0 : 1),
  }
}

function pointer(clientY: number): PointerEvent {
  const grip = { setPointerCapture: () => {} }
  return { button: 0, pointerId: 1, clientY, currentTarget: grip } as unknown as PointerEvent
}

test('pulling the grip scrolls whole lines, and letting go springs back and stops', () => {
  const frames = withFrames()
  const track = ref({ clientHeight: 2 * REACH, getBoundingClientRect: () => ({ top: 0, height: 2 * REACH }) } as unknown as HTMLElement)
  const lines: number[] = []
  const jog = useJog(track, (count) => lines.push(count))

  jog.onPointerDown(pointer(0)) // the very top of the track: full pull upwards
  assert.equal(jog.pulling.value, true)
  assert.equal(jog.offset.value, -REACH)
  frames.tick(0)
  frames.tick(1000) // one second at the top speed
  assert.equal(lines.reduce((sum, count) => sum + count, 0), -MAX_LINES_PER_SECOND)

  jog.stop()
  assert.equal(jog.pulling.value, false)
  assert.equal(jog.offset.value, 0)
  assert.equal(frames.pendingFrames(), 0)
  const scrolled = lines.length
  frames.tick(1000)
  assert.equal(lines.length, scrolled)
})

test('a touch in the middle of the track does not scroll', () => {
  const frames = withFrames()
  const track = ref({ clientHeight: 2 * REACH, getBoundingClientRect: () => ({ top: 0, height: 2 * REACH }) } as unknown as HTMLElement)
  const lines: number[] = []
  const jog = useJog(track, (count) => lines.push(count))
  jog.onPointerDown(pointer(REACH))
  frames.tick(0)
  frames.tick(1000)
  assert.deepEqual(lines, [])
  jog.stop()
})
