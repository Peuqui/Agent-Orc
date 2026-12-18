// A dictation belongs to what is dictated into (an agent's message field, the notes), not to the component
// that shows it: a workspace column is a page of its own in an iframe, and changing the view or the workspace
// removes it, while the recording is to go on and be stopped later. So the page at the top of the tab, which
// stays, records and transcribes. A field shown again takes part in the running dictation; the text goes to
// the field that is there when it is ready.
import { effectScope, watch } from 'vue'
import type { DictationDevice } from './api'
import type { DictationEngine } from './composables/useSettings'

export type DictationState = 'idle' | 'recording' | 'transcribing' | 'listening'

/** How a dictation stands, as its buttons show it. */
export interface DictationSnapshot {
  state: DictationState
  device: DictationDevice
  /** What the microphone uses; null until the server's settings have arrived. */
  engine: DictationEngine | null
  microphone: boolean
  onGpu: boolean
  /** A recording the STT-Suite did not take is kept, to be sent again. */
  failed: boolean
}

export interface Recorder {
  /** Read reactively. */
  snapshot: () => DictationSnapshot
  toggleMicrophone: () => void
  cancel: () => void
  retry: () => void
}

export interface DictationField {
  /** `changed` now and whenever the dictation's state changes. */
  changed: (snapshot: DictationSnapshot) => void
  /** Take the dictated text; false if the field cannot yet. */
  take: (text: string, interrupted: boolean) => boolean
}

export interface DictationHandle {
  toggleMicrophone: () => void
  cancel: () => void
  retry: () => void
  /** Offer the texts no field has taken yet to this one. */
  collect: () => void
  close: () => void
}

interface Watcher extends DictationField {
  page: Window
}

interface Entry {
  recorder: Recorder
  watchers: Set<Watcher>
  held: { text: string; interrupted: boolean }[]
}

export interface DictationHost {
  open: (key: string, page: Window, field: DictationField) => DictationHandle
}

export function createDictationHost(
  createRecorder: (onText: (text: string, interrupted: boolean) => void) => Recorder,
  /** A text no field is there for; false to hold it for the next one. */
  unclaimed: (key: string, text: string) => boolean,
): DictationHost {
  const entries = new Map<string, Entry>()

  /** The watchers whose page is still there (a removed iframe's window reports itself closed). */
  function present(entry: Entry): Watcher[] {
    for (const watcher of entry.watchers) if (watcher.page.closed) entry.watchers.delete(watcher)
    return [...entry.watchers]
  }

  function deliver(key: string, entry: Entry, text: string, interrupted: boolean): void {
    // The field opened last is the one in view.
    if (present(entry).reverse().some((watcher) => watcher.take(text, interrupted))) return
    if (!unclaimed(key, text)) entry.held.push({ text, interrupted })
  }

  function create(key: string): Entry {
    // Detached: it outlives whoever asked for it first.
    return effectScope(true).run(() => {
      const recorder = createRecorder((text, interrupted) => deliver(key, entry, text, interrupted))
      const entry: Entry = { recorder, watchers: new Set(), held: [] }
      watch(recorder.snapshot, (snapshot) => present(entry).forEach((watcher) => watcher.changed(snapshot)))
      return entry
    }) as Entry
  }

  return {
    open(key, page, field) {
      const entry = entries.get(key) ?? create(key)
      entries.set(key, entry)
      const watcher: Watcher = { page, changed: field.changed, take: field.take }
      entry.watchers.add(watcher)
      field.changed(entry.recorder.snapshot())
      const collect = (): void => {
        entry.held = entry.held.filter((held) => !watcher.take(held.text, held.interrupted))
      }
      collect()
      return {
        toggleMicrophone: entry.recorder.toggleMicrophone,
        cancel: entry.recorder.cancel,
        retry: entry.recorder.retry,
        collect,
        close: () => entry.watchers.delete(watcher),
      }
    },
  }
}
