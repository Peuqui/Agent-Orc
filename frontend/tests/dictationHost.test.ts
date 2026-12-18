import assert from 'node:assert/strict'
import { test } from 'node:test'
import { nextTick, ref } from 'vue'
import { createDictationHost, type DictationSnapshot, type DictationState } from '../src/dictationHost.ts'

/** A recorder driven by hand: toggling starts and ends it, `say` delivers its text. */
function setup(unclaimed: (key: string, text: string) => boolean = () => false) {
  const recorders: { say: (text: string) => void }[] = []
  const host = createDictationHost((onText) => {
    const state = ref<DictationState>('idle')
    recorders.push({ say: (text) => onText(text, false) })
    return {
      snapshot: () => ({ state: state.value, device: 'cpu', engine: 'stt-suite', microphone: true, onGpu: false, failed: false }),
      toggleMicrophone: () => (state.value = state.value === 'idle' ? 'recording' : 'idle'),
      cancel: () => (state.value = 'idle'),
      retry: () => {},
    }
  }, unclaimed)
  return { host, recorders }
}

/** A field on a page of its own, which can be removed. */
function field(taking = true) {
  const page = { closed: false } as Window
  const seen: DictationState[] = []
  const texts: string[] = []
  return {
    page,
    seen,
    texts,
    taking,
    changed(snapshot: DictationSnapshot) {
      seen.push(snapshot.state)
    },
    take(text: string) {
      if (this.taking) texts.push(text)
      return this.taking
    },
  }
}

test('a dictation goes on without its field and is taken up by the field shown again', async () => {
  const { host, recorders } = setup()
  const first = field()
  const handle = host.open('agent:a', first.page, { changed: (s) => first.changed(s), take: (t) => first.take(t) })
  handle.toggleMicrophone()
  await nextTick()
  handle.close()

  const second = field()
  const again = host.open('agent:a', second.page, { changed: (s) => second.changed(s), take: (t) => second.take(t) })
  assert.deepEqual(second.seen, ['recording'])
  again.toggleMicrophone()
  await nextTick()
  recorders[0].say('hello')
  assert.equal(recorders.length, 1)
  assert.deepEqual(second.seen, ['recording', 'idle'])
  assert.deepEqual(second.texts, ['hello'])
  assert.deepEqual(first.texts, [])
})

test('every agent has its own dictation', () => {
  const { host, recorders } = setup()
  host.open('agent:a', field().page, field())
  host.open('agent:b', field().page, field())
  assert.equal(recorders.length, 2)
})

test('a text without a field goes where unclaimed texts go', () => {
  const kept: string[] = []
  const { host, recorders } = setup((key, text) => (kept.push(`${key} ${text}`), true))
  const gone = field()
  host.open('agent:a', gone.page, { changed: () => {}, take: (t) => gone.take(t) })
  // Its iframe was removed without the field closing.
  ;(gone.page as { closed: boolean }).closed = true
  recorders[0].say('late')
  assert.deepEqual(kept, ['agent:a late'])
  assert.deepEqual(gone.texts, [])
})

test('a held text goes to the field that can take it', () => {
  const { host, recorders } = setup()
  const notes = field(false)
  const handle = host.open('note', notes.page, { changed: () => {}, take: (t) => notes.take(t) })
  recorders[0].say('idea')
  assert.deepEqual(notes.texts, [])
  notes.taking = true
  handle.collect()
  handle.collect()
  assert.deepEqual(notes.texts, ['idea'])
})
