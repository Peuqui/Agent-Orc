import { computed, onScopeDispose, ref } from 'vue'
import { api, type DictationService } from './api'
import type { DictationState, Recorder } from './dictationHost'
import { dictationOnGpu, refreshDictationService, watchDictationService } from './dictationService'
import { useSettings, type DictationEngine } from './composables/useSettings'
import { i18n } from './i18n'
import { loadSignals, playSignal } from './sounds'

// Recording formats the STT-Suite is fed with (agent_orc.dictation.AUDIO_SUFFIXES),
// best first: Chrome records WebM, Firefox Ogg, Safari MP4.
const RECORDING_TYPES = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4']

/** The parts of the Web Speech API used here; TypeScript's DOM types do not include it. */
interface SpeechRecognitionLike {
  lang: string
  continuous: boolean
  interimResults: boolean
  onstart: (() => void) | null
  onaudiostart: (() => void) | null
  addEventListener(type: string, listener: (event: { error?: string }) => void): void
  onresult: ((event: { resultIndex: number; results: SpeechResults }) => void) | null
  onerror: ((event: { error: string }) => void) | null
  onend: (() => void) | null
  start(): void
  stop(): void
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
// The browser's error codes for a refusal (the microphone, or its recognition service), shown in words.
const REFUSALS = ['not-allowed', 'service-not-allowed']
// How long the browser's recognition may take to report that it listens (the first time it also asks for the
// microphone) or that it ended. Some report neither, and the button stayed red for good (Android 10 tablet).
const RECOGNITION_ANSWER_MILLISECONDS = 10_000
// After a stop, this long without a further result ends the dictation: Android's Chrome has the text within a
// quarter of a second but reports the end many seconds later, or not at all.
const RECOGNITION_SETTLE_MILLISECONDS = 1_500
// A new dictation waits for the end of the one before (a tablet refused starts while it was still ending),
// but not longer than this for an end that is never reported.
const RECOGNITION_END_MILLISECONDS = 20_000

// One recognition for all dictation fields, used again and again as Google's own demo does. It runs from
// start() until it reports its end, which may be well after the text was taken.
let sharedRecognition: SpeechRecognitionLike | null = null
const recognitionRunning = ref(false)
let endLimit: number | undefined

// Temporary: every event of the browser's recognition goes to the server's log, without the spoken text.
function trace(event: string, detail = ''): void {
  api.logBrowserDictation(event, detail).catch((error) => console.error(error))
}

function createRecognition(Recognition: SpeechRecognitionClass): SpeechRecognitionLike {
  const created = new Recognition()
  for (const name of ['audiostart', 'soundstart', 'speechstart', 'speechend', 'soundend', 'audioend', 'nomatch', 'error', 'end']) {
    // Listeners of their own: they still report once the dictation has let go of the recognition.
    created.addEventListener(name, (event) => trace(name, event.error))
  }
  return created
}

function recognitionEnded(): void {
  window.clearTimeout(endLimit)
  recognitionRunning.value = false
}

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
 * The recording of one dictation field, through the engine chosen for this device in the settings menu. With
 * the STT-Suite the browser records and the service transcribes on the device the user picked; with the browser
 * chosen, or without an STT-Suite service, the browser's own recognition listens. Either way the microphone
 * button starts and ends a dictation, and its text comes as one piece at the end. It is not tied to the field:
 * it lives on the page at the top of the tab (dictationHost.ts).
 */
export function createRecorder(
  /** `interrupted`: the dictation ended by an error, so what came is maybe not all that was said: it is never
   * sent without the user seeing it. */
  onText: (text: string, interrupted: boolean) => void,
  onError: (error: unknown) => void,
): Recorder {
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
  // Only the microphone button (or an error) ends listening: the browser stops by itself after a sentence and is
  // started again then, so a pause to think does not end the dictation. What was heard comes as one text at the end.
  let ending = false
  let interrupted = false
  // Set by cancel(): what was recorded or heard is thrown away, not transcribed.
  let cancelled = false
  // Runs while an answer of the browser's recognition (listening, ended) is awaited.
  let answerLimit: number | undefined
  // The start tone sounds before the microphone opens: a press meanwhile changes nothing. The same while the
  // browser's recognition has not yet reported that it listens.
  let starting = false
  let heard: string[] = []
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
      const { text } = await api.dictate(audio, device.value)
      if (text) onText(text, false)
    } catch (error) {
      failedAudio.value = audio
      onError(error)
    } finally {
      state.value = 'idle'
      void refreshDictationService()
    }
  }

  /** After a stop, with text heard: it is taken once no more follows. */
  function settle(listener: SpeechRecognitionLike): void {
    window.clearTimeout(answerLimit)
    answerLimit = window.setTimeout(() => finishListening(listener), RECOGNITION_SETTLE_MILLISECONDS)
  }

  function awaitAnswer(listener: SpeechRecognitionLike): void {
    window.clearTimeout(answerLimit)
    answerLimit = window.setTimeout(() => {
      interrupted = true
      trace('time-limit', `ending=${ending} heard=${heard.length}`)
      onError(new Error(i18n.global.t('dictation.browserSilent')))
      // Not yet asked to stop where it never reported that it listens.
      if (!ending) listener.stop()
      finishListening(listener)
    }, RECOGNITION_ANSWER_MILLISECONDS)
  }

  /** Ends the browser's dictation, whether or not its recognition reported the end: nothing it says later counts.
   * A recognition still running is not aborted but left to end by itself; until then no new one starts. */
  function finishListening(listener: SpeechRecognitionLike): void {
    window.clearTimeout(answerLimit)
    listener.onstart = listener.onaudiostart = listener.onresult = listener.onerror = null
    listener.onend = recognitionRunning.value ? recognitionEnded : null
    if (recognitionRunning.value) endLimit = window.setTimeout(recognitionEnded, RECOGNITION_END_MILLISECONDS)
    recognition = null
    starting = false
    state.value = 'idle'
    const text = heard.filter(Boolean).join(' ')
    heard = []
    playSignal(cancelled ? 'cancel' : 'stop', dictationSounds.value).catch(onError)
    if (!cancelled && text) onText(text, interrupted)
  }

  async function startListening(): Promise<void> {
    if (BrowserRecognition === undefined) return
    await soundStart()
    const listener = (sharedRecognition ??= createRecognition(BrowserRecognition))
    listener.lang = language.value
    // One sentence at a time, started again in onend until the button ends it: in continuous mode a tablet's
    // Chrome went on listening after stop(), for more than a minute.
    listener.continuous = false
    listener.interimResults = false
    listener.onstart = () => trace('start', `ending=${ending}`)
    // Red only once the microphone is open: "start" comes seconds earlier on a tablet, and what was said
    // in between was lost.
    listener.onaudiostart = () => {
      // Also reported after a restart, which a stop may have overtaken: then the end is still awaited.
      if (ending) return
      window.clearTimeout(answerLimit)
      starting = false
      state.value = 'listening'
    }
    listener.onresult = (event) => {
      trace('result', `from=${event.resultIndex} count=${event.results.length}`)
      for (let index = event.resultIndex; index < event.results.length; index++) {
        const result = event.results[index]
        if (result.isFinal) heard.push(result[0].transcript.trim())
      }
      if (ending && heard.length > 0) settle(listener)
    }
    // "no-speech" is a silence before anything was said: it ends like any other silence.
    listener.onerror = (event) => {
      if (event.error === 'no-speech') return
      ending = true
      interrupted = true
      onError(new Error(REFUSALS.includes(event.error) ? i18n.global.t('dictation.browserRefused') : event.error))
    }
    listener.onend = () => {
      if (!ending) {
        try {
          listener.start()
          awaitAnswer(listener)
          return
        } catch (error) {
          // Some browsers start only from a tap (Safari), which the restart is not: the dictation ends here.
          interrupted = true
          onError(error)
        }
      }
      recognitionEnded()
      finishListening(listener)
    }
    ending = false
    interrupted = false
    cancelled = false
    trace('call start', language.value)
    listener.start()
    recognitionRunning.value = true
    recognition = listener
    starting = true
    awaitAnswer(listener)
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
    if (starting || (engine.value === 'browser' && state.value === 'idle' && recognitionRunning.value)) return
    if (state.value === 'listening' && recognition) {
      ending = true
      // Shown as at work until the browser has ended: it may take a while, and some never answer.
      state.value = 'transcribing'
      trace('call stop')
      recognition.stop()
      if (heard.length > 0) settle(recognition)
      else awaitAnswer(recognition)
    } else if (state.value === 'idle' && engine.value === 'browser') startListening().catch(onError)
    else if (state.value === 'recording') endRecording()
    else if (state.value === 'idle') startRecording().catch(onError)
  }

  /** Throws a running dictation away: nothing is transcribed. As in Mundwerk, only while it records or listens. */
  function cancel(): void {
    if (!active.value) return
    cancelled = true
    ending = true
    // Its tone once the microphone is closed (endRecording, finishListening).
    if (state.value === 'recording') endRecording()
    else if (recognition) {
      trace('cancel')
      recognition.stop()
      finishListening(recognition)
    }
  }

  return {
    snapshot: () => ({
      // Busy as long as the browser's recognition of the dictation before has not ended.
      state: state.value === 'idle' && engine.value === 'browser' && recognitionRunning.value ? 'transcribing' : state.value,
      device: device.value,
      engine: engine.value,
      microphone: microphone.value,
      onGpu: onGpu.value,
      failed: failedAudio.value !== null,
    }),
    retry,
    toggleMicrophone,
    cancel,
  }
}
