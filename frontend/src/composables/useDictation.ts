import { computed, onScopeDispose, shallowRef, type UnwrapNestedRefs } from 'vue'
import type { DictationHandle, DictationSnapshot } from '../dictationHost'
import { refreshDictationService } from '../dictationService'
import { hostedDictation } from '../dictations'

/**
 * Speech input of a field: the dictation of `key` (an agent's, or the notes'), which goes on when the field is
 * gone and is taken up by the field shown again (dictationHost.ts). `take` puts the text into the field;
 * `interrupted` means the dictation ended by an error.
 */
export function useDictation(key: string, take: (text: string, interrupted: boolean) => boolean) {
  const snapshot = shallowRef<DictationSnapshot>()
  const handle: DictationHandle = hostedDictation(key, { changed: (now) => (snapshot.value = now), take })
  onScopeDispose(handle.close)
  // Set by the host as the field opens.
  const now = (): DictationSnapshot => snapshot.value as DictationSnapshot
  const state = computed(() => now().state)
  // Recording or listening: what is said is being taken in (it can still be cancelled).
  const active = computed(() => state.value === 'recording' || state.value === 'listening')

  // A field opened anew sees the service as it is now, and so does every other field.
  void refreshDictationService()

  // Escape cancels, but only a running dictation: otherwise it goes where it went (in the terminal it interrupts
  // the agent). Caught before the page sees it, so it does not reach the terminal either.
  function cancelOnEscape(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || !active.value) return
    event.preventDefault()
    event.stopPropagation()
    handle.cancel()
  }
  window.addEventListener('keydown', cancelOnEscape, { capture: true })
  onScopeDispose(() => window.removeEventListener('keydown', cancelOnEscape, { capture: true }))

  return {
    state,
    active,
    device: computed(() => now().device),
    onGpu: computed(() => now().onGpu),
    engine: computed(() => now().engine),
    microphone: computed(() => now().microphone),
    failed: computed(() => now().failed),
    retry: handle.retry,
    toggleMicrophone: handle.toggleMicrophone,
    cancel: handle.cancel,
    collect: handle.collect,
  }
}

/** What the dictation buttons need: the result of useDictation, wrapped in reactive(). */
export type Dictation = UnwrapNestedRefs<ReturnType<typeof useDictation>>
