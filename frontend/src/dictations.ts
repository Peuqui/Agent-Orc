// Ties the dictation host (dictationHost.ts) to the page at the top of the tab, and reaches it from any page.
import { appendDictated } from './composables/useDrafts'
import { useToast } from './composables/useToast'
import { createDictationHost, type DictationField, type DictationHandle, type DictationHost } from './dictationHost'
import { createRecorder } from './dictationRecorder'

const HOST_KEY = 'agentOrcDictations'
const AGENT_PREFIX = 'agent:'

export const agentDictation = (sessionId: string): string => AGENT_PREFIX + sessionId
export const NOTE_DICTATION = 'note'

/** Called once as the app starts: on the page at the top of the tab, the recording is done here. */
export function hostDictations(): void {
  if (window.self !== window.top) return
  ;(window as unknown as Record<string, DictationHost>)[HOST_KEY] = createDictationHost(
    (onText) => createRecorder(onText, (error) => useToast().error(error)),
    (key, text) => {
      // Without its field an agent's text waits in the draft; a note's needs the editor.
      if (!key.startsWith(AGENT_PREFIX)) return false
      appendDictated(key.slice(AGENT_PREFIX.length), text)
      return true
    },
  )
}

export function hostedDictation(key: string, field: DictationField): DictationHandle {
  return ((window.top ?? window) as unknown as Record<string, DictationHost>)[HOST_KEY].open(key, window, field)
}
