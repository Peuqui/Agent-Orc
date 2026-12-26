import assert from 'node:assert/strict'
import { test } from 'node:test'
import { isUnread, mergeTurns, shownTexts, spokenAs, stoppedUnanswered, unreadTexts, uploadMentions } from '../src/answers.ts'

const text = (id: string, time: string) => ({ id, time, text: id })
const turn = (id: string, texts: ReturnType<typeof text>[]) => ({
  id,
  time: texts[0]?.time ?? '',
  prompt: id,
  images: 0,
  texts,
  interjections: [],
  stops: [],
  auto_yes: [],
})

const turns = [
  turn('t1', [text('a', '2026-10-06T10:00:01Z'), text('b', '2026-10-06T10:00:05Z')]),
  turn('t2', [text('c', '2026-10-06T10:01:00Z')]),
  turn('t3', []),
]

test('only the last text of a request is shown, unless all are', () => {
  assert.deepEqual(shownTexts(turns[0], false).map((t) => t.id), ['b'])
  assert.deepEqual(shownTexts(turns[0], true).map((t) => t.id), ['a', 'b'])
  assert.deepEqual(shownTexts(turns[2], false), [])
})

test('what is new is what was written after the time seen, in order', () => {
  assert.deepEqual(unreadTexts(turns, false, '').map((t) => t.id), ['b', 'c'])
  assert.deepEqual(unreadTexts(turns, true, '2026-10-06T10:00:02Z').map((t) => t.id), ['b', 'c'])
  assert.deepEqual(unreadTexts(turns, false, '2026-10-06T10:01:00Z'), [])
})

test('what the user typed during an answer gets a summary of its own', () => {
  const interjection = (time: string, pending = false) => ({ id: time, time, text: 'x', images: 0, pending })
  const request = {
    ...turn('t', [
      text('a1', '2026-10-06T10:00:01Z'),
      text('a2', '2026-10-06T10:00:02Z'),
      text('b1', '2026-10-06T10:00:11Z'),
      text('b2', '2026-10-06T10:00:12Z'),
      text('c1', '2026-10-06T10:00:21Z'),
    ]),
    interjections: [interjection('2026-10-06T10:00:10Z'), interjection('2026-10-06T10:00:20Z')],
  }
  assert.deepEqual(shownTexts(request, false).map((t) => t.id), ['a2', 'b2', 'c1'])
  assert.deepEqual(shownTexts(request, true).map((t) => t.id), ['a1', 'a2', 'b1', 'b2', 'c1'])
  // A message not delivered yet does not end a stretch.
  const waiting = { ...request, interjections: [interjection('2026-10-06T10:00:10Z', true)] }
  assert.deepEqual(shownTexts(waiting, false).map((t) => t.id), ['c1'])
})

test('pictures attached in Agent-Orc are told apart from the message text', () => {
  const shown = uploadMentions('Schau @.agent-orc/uploads/20261006-200131-image.png und\n@.agent-orc/uploads/b.JPG an')
  assert.deepEqual(shown.files, ['20261006-200131-image.png', 'b.JPG'])
  assert.equal(shown.text, 'Schau und\nan')
  assert.deepEqual(uploadMentions('@.agent-orc/uploads/x.png'), { text: '', files: ['x.png'] })
  // Other files and other folders stay what they are: text.
  assert.deepEqual(uploadMentions('@.agent-orc/uploads/plan.pdf und @docs/x.png'), {
    text: '@.agent-orc/uploads/plan.pdf und @docs/x.png',
    files: [],
  })
})

test('a request is marked as spoken by the latest one sent before it with the same text', () => {
  const turn = { id: 't', time: '2026-10-07T10:00:05.000Z', prompt: 'starte die Tests', images: 0, texts: [], interjections: [], stops: [], auto_yes: [] }
  const spoken = (id: string, time: string, request = 'starte die Tests') => ({ id, time, request, heard: 'x', score: null, recording: true })
  const earlier = spoken('a', '2026-10-07T10:00:01+00:00')
  const later = spoken('b', '2026-10-07T10:00:04.500000+00:00')
  assert.equal(spokenAs(turn, [earlier, later])?.id, 'b')
  // Sent after the request, or with other words: not this one.
  assert.equal(spokenAs(turn, [spoken('c', '2026-10-07T10:01:00+00:00'), spoken('d', '2026-10-07T10:00:04+00:00', 'etwas anderes')]), undefined)
})

test('a text is new until it or a newer one was seen', () => {
  const written = text('b', '2026-10-06T10:00:05Z')
  assert.equal(isUnread(written, '2026-10-06T10:00:01Z'), true)
  assert.equal(isUnread(written, '2026-10-06T10:00:05Z'), false)
  assert.equal(isUnread(written, '2026-10-06T10:00:09Z'), false)
})

test('a reload from the newest request held keeps the older ones and takes what came', () => {
  const grown = turn('t3', [text('d', '2026-10-06T10:02:00Z')])
  const merged = mergeTurns(turns, [grown, turn('t4', [])], 't3', 20)
  assert.deepEqual(merged.map((t) => t.id), ['t1', 't2', 't3', 't4'])
  assert.deepEqual(merged[2].texts.map((t) => t.id), ['d'])
  // Never more than the newest `limit` requests.
  assert.deepEqual(mergeTurns(turns, [grown, turn('t4', [])], 't3', 2).map((t) => t.id), ['t3', 't4'])
})

test('an answer that does not start with the request asked from is all there is', () => {
  const fresh = [turn('n1', [])]
  assert.deepEqual(mergeTurns(turns, fresh, 't3', 20), fresh)
  assert.deepEqual(mergeTurns([], fresh, undefined, 20), fresh)
  assert.deepEqual(mergeTurns(turns, [], 't3', 20), [])
})

test('a request counts as stopped early only without answer and stop, and found resting after it', () => {
  const asked = { ...turn('t', []), time: '2026-10-06T10:00:00.000Z' }
  const after = Date.parse(asked.time) / 1000 + 5
  assert.equal(stoppedUnanswered(asked, after), true)
  assert.equal(stoppedUnanswered(asked, null), false)
  // An earlier stop says nothing about a request sent since.
  assert.equal(stoppedUnanswered(asked, after - 10), false)
  assert.equal(stoppedUnanswered({ ...asked, texts: [text('a', asked.time)] }, after), false)
  assert.equal(stoppedUnanswered({ ...asked, stops: [{ id: 's', time: asked.time }] }, after), false)
})
