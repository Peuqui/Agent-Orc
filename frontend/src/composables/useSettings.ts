import { type Ref, computed, ref, watch } from 'vue'
import { PHONE_WIDTH } from '../device'
import type { DictationDevice } from '../api'
import { sharedSetting } from './useSharedSettings'
import type { DictationSounds } from '../sounds'

// Settings of this device (a phone scrolls and reads differently than a desktop), kept in the
// browser. The workspace's iframes share the storage; the storage event tells them about a
// change made in another document.
export const DEFAULT_SCROLL_LINES = 3
export const MIN_SCROLL_LINES = 1
export const MAX_SCROLL_LINES = 20
// xterm.js sets lines without any spacing (1.0), which reads cramped.
export const DEFAULT_LINE_HEIGHT = 1.2
export const MIN_LINE_HEIGHT = 1
export const MAX_LINE_HEIGHT = 1.6
export const LINE_HEIGHT_STEP = 0.05
// Font sizes in pixels, for the terminal and for the views (answers, notes, conversations,
// files, consumption) alike, so both are set in the same unit and within the same bounds.
export const DEFAULT_FONT_SIZE = 14
export const MIN_FONT_SIZE = 8
export const MAX_FONT_SIZE = 28

// Size of the controls (headers, tab rows, bottom bars, key rows) in percent: a tablet wants them
// larger than a desktop does. Applied as the CSS zoom of `.controls-zoom` (style.css).
export const DEFAULT_CONTROLS_SCALE = 100
export const MIN_CONTROLS_SCALE = 70
export const MAX_CONTROLS_SCALE = 250
export const CONTROLS_SCALE_STEP = 10

// Size of everything on a touch device, in percent (viewport.ts).
export const DEFAULT_DISPLAY_SCALE = 100
export const MIN_DISPLAY_SCALE = 50
export const MAX_DISPLAY_SCALE = 150
export const DISPLAY_SCALE_STEP = 5

// Noto Sans Symbols 2 follows each font for the symbols Claude Code draws (⏵ ⏺ ● ✻ ⎿), which
// the monospace fonts lack; also shipped with the app (OFL), as phones often have none.
const SYMBOLS = '"Noto Sans Symbols 2"'
/** Terminal fonts: monospace, as the agents draw tables and frames from characters. */
export const TERMINAL_FONTS = {
  // Shipped with the app (OFL), so every device shows the same font made for screens.
  jetbrains: `"JetBrains Mono Variable", ${SYMBOLS}, ui-monospace, monospace`,
  system: `ui-monospace, "Cascadia Mono", "DejaVu Sans Mono", ${SYMBOLS}, monospace`,
} as const
/** Loading these characters fetches every font part the terminal needs before it draws. */
export const FONT_SAMPLE = 'Aä⏵⏺●✻⎿⠋∑'
export type TerminalFont = keyof typeof TERMINAL_FONTS

const updatersByKey = new Map<string, (stored: string) => void>()

window.addEventListener('storage', (event) => {
  if (event.key !== null && event.newValue !== null) updatersByKey.get(event.key)?.(event.newValue)
})

/** A setting stored under key; serialize turns its value into text, parse back into the value. */
function setting<T>(key: string, initial: T, parse: (stored: string) => T, serialize: (value: T) => string = String): Ref<T> {
  const stored = localStorage.getItem(key)
  const value = ref(stored === null ? initial : parse(stored)) as Ref<T>
  // What arrived from another document is not stored again: every document would otherwise
  // write back the older value it heard last, and the documents keep correcting each other
  // (two quick steps of the font size made it jump between two sizes for good). The watcher
  // runs at once, so the flag covers exactly that change.
  let fromOtherDocument = false
  watch(
    value,
    (current) => {
      if (!fromOtherDocument) localStorage.setItem(key, serialize(current))
    },
    { flush: 'sync' },
  )
  updatersByKey.set(key, (text) => {
    fromOtherDocument = true
    value.value = parse(text)
    fromOtherDocument = false
  })
  return value
}

/** Lines one wheel notch or swipe step scrolls in the terminal. */
const scrollLines = setting('agent-orc-scroll-lines', DEFAULT_SCROLL_LINES, Number)
/** Line spacing of the terminal, as a multiple of the font size. */
const lineHeight = setting('agent-orc-line-height', DEFAULT_LINE_HEIGHT, Number)
/** Font size of every terminal of this device. */
const fontSize = setting('agent-orc-font-size', DEFAULT_FONT_SIZE, Number)
/** Font size of every view of this device: the base size its texts are scaled from (useViewZoom). */
const viewFontSize = setting('agent-orc-view-font-size', DEFAULT_FONT_SIZE, Number)
/** The question of a request stays at the top of the answers while its answers scroll (a phone's screen is too small for it, so off there at first). */
const pinQuestion = setting('agent-orc-pin-question', !PHONE_WIDTH.matches, (stored) => stored === 'true')
/** Size of the controls of this device in percent (see DEFAULT_CONTROLS_SCALE). */
const controlsScale = setting('agent-orc-controls-scale', DEFAULT_CONTROLS_SCALE, Number)
/** Display size of this device in percent (see DEFAULT_DISPLAY_SCALE). */
const displayScale = setting('agent-orc-display-scale', DEFAULT_DISPLAY_SCALE, Number)
const terminalFont = setting<TerminalFont>(
  'agent-orc-terminal-font',
  'jetbrains',
  (stored) => stored as TerminalFont,
)

/** What recognises the dictations on this device: the STT-Suite, or the browser's own recognition, which depends
 * on the browser (Chrome sends the audio to Google, Firefox has none). */
export type DictationEngine = 'stt-suite' | 'browser'
const dictationEngine = setting<DictationEngine>('agent-orc-dictation-engine', 'stt-suite', (stored) => stored as DictationEngine)

// What is the same on every device lives on the server (shared_settings.py, useSharedSettings.ts); what depends on
// the device itself (fonts, scrolling, the dictation, the browser's voices, the columns) is kept here, in the browser.

/** A dictation on this device goes to the agent as soon as it is transcribed, without pressing send. */
const dictationSendsAtOnce = setting('agent-orc-dictation-sends-at-once', false, (stored) => stored === 'true')

/** Where the STT-Suite transcribes the dictations of this device: the CPU unless the GPU was chosen on purpose. */
const dictationDevice = setting<DictationDevice>('agent-orc-dictation-device', 'cpu', (stored) => stored as DictationDevice)

/** The tones when the microphone starts and stops on this device: a phone's small speaker plays the rich ones
 * less cleanly than a desktop's. */
const dictationSounds = setting<DictationSounds>('agent-orc-dictation-sounds', 'sine', (stored) => stored as DictationSounds)

/** The microphone this device records dictations with, as the browser's device id; empty: the one the system gives.
 * On a phone coupled to a car the system gives the car's, over Bluetooth: that opens the call's audio path, and
 * Android kept every later reading on it, in call quality. */
const dictationMicrophone = setting('agent-orc-dictation-microphone', '', String)

/** Per conversation of AI-Connect (its key), the last message read on this device. */
const peerMessagesSeen = setting<Record<string, number>>('agent-orc-peers-seen', {}, JSON.parse, JSON.stringify)

export function usePeerMessagesSeen(): Ref<Record<string, number>> {
  return peerMessagesSeen
}

/** What a terminal shows: the terminal itself, or the agent's answers in short (AnswersFeed). */
export type TerminalView = 'terminal' | 'answers'
/** What this agent's terminal shows; each agent has its own. The answers are what it shows first, the terminal itself is one tap away. */
export function useTerminalView(sessionId: string): Ref<TerminalView> {
  return setting<TerminalView>(`agent-orc-terminal-view:${sessionId}`, 'answers', (stored) => stored as TerminalView)
}
/** What reads answers aloud on this device: the engine (speech.ts), its voice, and its speed and pitch as overrides
 * (none: the engine's own). The engine is the device's own choice (the browser's voices on one, the TTS-Suite on
 * another); its id is one of speechEngines, the browser's until the server's are known. */
// The browser's own voices: an engine every device has.
const BROWSER_ENGINE = 'browser'
const speechEngine = setting('agent-orc-speech-engine', BROWSER_ENGINE, String)
// What is chosen with an engine (a room of the Echo, a voice of the TTS service) is kept on the server, one for each; the
// voices of the browser are the device's own and stay in the browser.
const browserVoice = setting(`agent-orc-speech-voice:${BROWSER_ENGINE}`, '', String)
const speechVoices = sharedSetting('speech_voices')
const voiceRefs = new Map<string, Ref<string>>()
export function useSpeechVoice(engineId: string): Ref<string> {
  if (engineId === BROWSER_ENGINE) return browserVoice
  let voice = voiceRefs.get(engineId)
  if (voice === undefined) {
    voice = computed({
      get: () => speechVoices.value[engineId] ?? '',
      set: (chosen: string) => {
        speechVoices.value = { ...speechVoices.value, [engineId]: chosen }
      },
    })
    voiceRefs.set(engineId, voice)
  }
  return voice
}
const speechRate = sharedSetting('speech_rate')
const speechPitch = sharedSetting('speech_pitch')
/** The agent's name is spoken before its answer, so one hears who is speaking. */
const speechAnnounceName = sharedSetting('speech_announce_name')
/** The workspace reads new answers of its columns aloud by itself, as they arrive. */
const speechAutoRead = setting('agent-orc-speech-auto-read', false, (stored) => stored === 'true')
/** Without a paragraph for listening, an answer is read up to this many characters. */
const speechMaxChars = sharedSetting('speech_max_chars')
/** Keep-warm prompts in a row while an agent of this server rests; then it goes cold. */
const keepWarmMaxPings = sharedSetting('keep_warm_max_pings')
const autoYesSeconds = sharedSetting('auto_yes_seconds')

/** Bumped when the extra keys were arranged anew: every open terminal fetches them again (the
 * arrangement itself is kept on the server, for every device). */
const extraKeysVersion = setting('agent-orc-extra-keys-version', 0, Number)

/** All rows of extra keys; folded, only the first (the config orders them). */
const extraKeysUnfolded = setting('agent-orc-extra-keys-unfolded', false, (stored) => stored === 'true')

/** One pixel larger (1) or smaller (-1), within the bounds. */
function stepWithinBounds(size: Ref<number>, delta: number): void {
  size.value = Math.min(MAX_FONT_SIZE, Math.max(MIN_FONT_SIZE, size.value + delta))
}

/** The terminal's font size; from the settings or a terminal. */
function stepFontSize(delta: number): void {
  stepWithinBounds(fontSize, delta)
}

/** The views' font size; from the settings or the editor. */
function stepViewFontSize(delta: number): void {
  stepWithinBounds(viewFontSize, delta)
}

/** The controls' size; from the settings. */
function stepControlsScale(direction: number): void {
  controlsScale.value = Math.min(
    MAX_CONTROLS_SCALE,
    Math.max(MIN_CONTROLS_SCALE, controlsScale.value + direction * CONTROLS_SCALE_STEP),
  )
}

/** The display size; from the settings. */
function stepDisplayScale(direction: number): void {
  displayScale.value = Math.min(
    MAX_DISPLAY_SCALE,
    Math.max(MIN_DISPLAY_SCALE, displayScale.value + direction * DISPLAY_SCALE_STEP),
  )
}

export function useSettings() {
  return {
    scrollLines,
    lineHeight,
    fontSize,
    stepFontSize,
    viewFontSize,
    stepViewFontSize,
    controlsScale,
    stepControlsScale,
    displayScale,
    stepDisplayScale,
    pinQuestion,
    terminalFont,
    dictationSendsAtOnce,
    dictationEngine,
    dictationDevice,
    dictationSounds,
    dictationMicrophone,
    extraKeysUnfolded,
    extraKeysVersion,
    speechEngine,
    speechRate,
    speechPitch,
    speechMaxChars,
    speechAnnounceName,
    speechAutoRead,
    keepWarmMaxPings,
    autoYesSeconds,
  }
}
