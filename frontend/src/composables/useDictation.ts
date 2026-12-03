import { computed, onScopeDispose, ref, type UnwrapNestedRefs } from 'vue'
import { api, type DictationService } from '../api'
import { transcribeForAgent } from '../dictationHost'
import { dictationOnGpu, refreshDictationService, watchDictationService } from '../dictationService'
import { useSettings, type DictationEngine } from './useSettings'
import { i18n } from '../i18n'
import { loadSignals, playSignal } from '../sounds'

// Recording formats the STT-Suite is fed with (agent_orc.dictation.AUDIO_SUFFIXES),
// best first: Chrome records WebM, Firefox Ogg, Safari MP4.
const RECORDING_TYPES = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4']

/** The parts of the Web Speech API used here; TypeScript's DOM types do not include it. */
interface SpeechRecognitionLike {
  lang: string
  continuous: boolean
  interimResults: boolean
  onresult: ((event: { resultIndex: number; results: SpeechResults }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  stop(): void
  abort(): void
}
type SpeechResults = ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }>
type SpeechRecognitionClass = new () => SpeechRecognitionLike

const speechWindow = window as unknown as {
  SpeechRecognition?: SpeechRecognitionClass
  webkitSpeechRecognition?: SpeechRecognitionClass
}
// Chrome has it (sending the audio to Google), Firefox does not.
const BrowserRecognition = speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition
export const hasBrowserRecognition = BrowserRecognition !== undefined

export type DictationState = 'idle' | 'recording' | 'transcribing' | 'listening'

export interface Microphone {
  id: string
  label: string
}

/** The microphones of this device. Their names come only once the page may use the microphone. */
export async function microphones(): Promise<Microphone[]> {
  const devices = await navigator.mediaDevices.enumerateDevices()
  return devices.filter((device) => device.kind === 'audioinput').map((device) => ({ id: device.deviceId, label: device.label }))
}

/**
 * Speech input, through the engine chosen for this device in the settings menu. With the STT-Suite the
 * browser records and the service transcribes on the device the user picked; with the browser chosen, or
 * without an STT-Suite service, the browser's own recognition listens. Either way the microphone button
 * starts and ends a dictation, and its text comes as one piece at the end.
 */

export function useDictation(
  /** `interrupted`: the dictation ended by an error, so what came is maybe not all that was said: it is never
   * sent without the user seeing it. */
  onText: (text: string, interrupted: boolean) => void,
  onError: (error: unknown) => void,
  /** The agent whose field is dictated into: transcribed on the page at the top of the tab (dictationHost.ts). */
  sessionId?: string,
) {
  const state = ref<DictationState>('idle')
  // Recording or listening: what is said is being taken in (it can still be cancelled).
  const active = computed(() => state.value === 'recording' || state.value === 'listening')
  // What recognises (this device's choice) and where the STT-Suite transcribes (the same on every device).
  const { dictationDevice: device, dictationEngine, dictationSounds, dictationMicrophone } = useSettings()
  // The service's state, the same for every field of the tab (dictationService.ts). Unknown until the server's
  // settings have arrived.
  const stt = ref<boolean | null>(null)
  // The service's state of the GPU workers: a dictation from any field may load one (with "auto" the service
  // decides on which machine a dictation runs) or find it gone.
  const service = ref<DictationService | null>(null)
  const language = ref('')
  onScopeDispose(
    watchDictationService((settings) => {
      stt.value = settings.stt
      language.value = settings.language
      service.value = settings.service
    }),
  )
  // Kept when the STT-Suite failed, so the dictation is not lost: it can be sent again, e.g. on the CPU.
  const failedAudio = ref<Blob | null>(null)
  let recorder: MediaRecorder | null = null
  // The microphone's stream while a recording runs.
  let openMicrophone: MediaStream | null = null
  let recognition: SpeechRecognitionLike | null = null
  // Only the microphone button (or an error) ends listening: the browser stops by itself after a silence and is
  // started again then, so a pause to think does not end the dictation. What was heard comes as one text at the end.
  let ending = false
  let interrupted = false
  // Set by cancel(): what was recorded or heard is thrown away, not transcribed.
  let cancelled = false
  // The start tone sounds before the microphone opens: a press meanwhile changes nothing.
  let starting = false
  let heard: string[] = []
  onScopeDispose(() => {
    ending = true
    heard = []
    recognition?.abort()
  })

  // What the microphone uses; null until the server's settings have arrived.
  const engine = computed<DictationEngine | null>(() => {
    if (stt.value === null) return null
    return stt.value ? dictationEngine.value : 'browser'
  })
  // Whether a dictation now may run on a GPU that holds a model (the mark on the button).
  const onGpu = computed(() => engine.value === 'stt-suite' && dictationOnGpu(device.value, service.value))
  const microphone = computed(
    () => engine.value === 'stt-suite' || (engine.value === 'browser' && hasBrowserRecognition),
  )

  // A field opened anew sees the service as it is now, and so does every other field.
  void refreshDictationService()
  // Ahead of the first dictation, so its tone sounds at once.
  loadSignals(dictationSounds.value).catch(onError)

  /** The start tone, to its end, before the microphone opens. An open microphone puts a phone into a call's
   * audio mode (echo cancellation, other sounds lowered), which made the tones quiet, cut off or echoing; the
   * puck, too, plays its ping first and then listens. */
  async function soundStart(): Promise<void> {
    starting = true
    try {
      await playSignal('start', dictationSounds.value)
    } finally {
      starting = false
    }
  }

  async function startRecording(): Promise<void> {
    const mimeType = RECORDING_TYPES.find((type) => MediaRecorder.isTypeSupported(type))
    if (mimeType === undefined) throw new Error('No supported audio recording format')
    // The one chosen for this device (useSettings), or the system's. One chosen that is not there (another
    // device's id, or unplugged) is an error: recording with the system's would open what it was chosen against.
    const chosen = dictationMicrophone.value
    if (chosen && !(await microphones()).some((candidate) => candidate.id === chosen)) {
      throw new Error(i18n.global.t('dictation.microphoneMissing'))
    }
    await soundStart()
    // Without echo cancellation: on a phone it puts the whole audio into a call's mode, so every tone around
    // the microphone came quieter, distorted, late or not at all, depending on how far the switch was. A
    // dictation needs none (nothing plays while it is taken in), and the speech models take the plain signal.
    const audio: MediaTrackConstraints = { echoCancellation: false }
    if (chosen) audio.deviceId = { exact: chosen }
    openMicrophone = await navigator.mediaDevices.getUserMedia({ audio })
    const chunks: Blob[] = []
    recorder = new MediaRecorder(openMicrophone, { mimeType })
    recorder.ondataavailable = (event) => chunks.push(event.data)
    recorder.onstop = () => {
      if (cancelled) state.value = 'idle'
      else void transcribe(new Blob(chunks, { type: mimeType }))
    }
    cancelled = false
    recorder.start()
    state.value = 'recording'
  }

  async function transcribe(audio: Blob): Promise<void> {
    state.value = 'transcribing'
    failedAudio.value = null
    try {
      const text = sessionId === undefined ? (await api.dictate(audio, device.value)).text : await transcribeForAgent(sessionId, audio, device.value)
      if (text) onText(text, false)
    } catch (error) {
      failedAudio.value = audio
      onError(error)
    } finally {
      state.value = 'idle'
      void refreshDictationService()
    }
  }

  async function startListening(): Promise<void> {
    if (BrowserRecognition === undefined) return
    await soundStart()
    const listener = new BrowserRecognition()
    listener.lang = language.value
    listener.continuous = true
    listener.interimResults = false
    listener.onresult = (event) => {
      for (let index = event.resultIndex; index < event.results.length; index++) {
        const result = event.results[index]
        if (result.isFinal) heard.push(result[0].transcript.trim())
      }
    }
    // "no-speech" is a silence before anything was said: it ends like any other silence. "aborted" follows a
    // cancel (abort()).
    listener.onerror = (event) => {
      if (event.error === 'no-speech' || cancelled) return
      ending = true
      interrupted = true
      onError(new Error(event.error))
    }
    listener.onend = () => {
      if (!ending) {
        try {
          listener.start()
          return
        } catch (error) {
          // Some browsers start only from a tap (Safari), which the restart is not: the dictation ends here.
          interrupted = true
          onError(error)
        }
      }
      recognition = null
      state.value = 'idle'
      const text = heard.filter(Boolean).join(' ')
      heard = []
      playSignal(cancelled ? 'cancel' : 'stop', dictationSounds.value).catch(onError)
      if (!cancelled && text) onText(text, interrupted)
    }
    recognition = listener
    ending = false
    interrupted = false
    cancelled = false
    listener.start()
    state.value = 'listening'
  }

  /** Closes the microphone at once and then sounds the end (or cancel): the tone need not wait for the recorder
   * to hand over its last data, and it sounds in the ordinary audio mode (see soundStart). The recorder ends
   * by itself once its microphone is closed and still hands over all it has (onstop). Closing it also takes
   * the browser's recording indicator away. */
  function endRecording(): void {
    for (const track of openMicrophone?.getTracks() ?? []) track.stop()
    openMicrophone = null
    playSignal(cancelled ? 'cancel' : 'stop', dictationSounds.value).catch(onError)
    recorder?.stop()
  }

  /** Send the recording that failed once more, with the device chosen now. */
  function retry(): void {
    if (failedAudio.value !== null && state.value === 'idle') void transcribe(failedAudio.value)
  }

  /** Microphone button: the engine chosen (the browser's recognition without a service). */
  function toggleMicrophone(): void {
    if (starting) return
    if (state.value === 'listening') {
      ending = true
      recognition?.stop()
    } else if (state.value === 'idle' && engine.value === 'browser') startListening().catch(onError)
    else if (state.value === 'recording') endRecording()
    else if (state.value === 'idle') startRecording().catch(onError)
  }

  /** Throws a running dictation away: nothing is transcribed. As in Mundwerk, only while it records or listens. */
  function cancel(): void {
    if (!active.value) return
    cancelled = true
    ending = true
    // Its tone once the microphone is closed (endRecording, onend).
    if (state.value === 'recording') endRecording()
    else recognition?.abort()
  }

  // Escape cancels, but only a running dictation: otherwise it goes where it went (in the terminal it interrupts
  // the agent). Caught before the page sees it, so it does not reach the terminal either.
  function cancelOnEscape(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || !active.value) return
    event.preventDefault()
    event.stopPropagation()
    cancel()
  }
  window.addEventListener('keydown', cancelOnEscape, { capture: true })
  onScopeDispose(() => window.removeEventListener('keydown', cancelOnEscape, { capture: true }))

  return {
    state,
    active,
    device,
    onGpu,
    engine,
    microphone,
    failedAudio,
    retry,
    toggleMicrophone,
    cancel,
  }
}

/** What the dictation buttons need: the result of useDictation, wrapped in reactive(). */
export type Dictation = UnwrapNestedRefs<ReturnType<typeof useDictation>>
