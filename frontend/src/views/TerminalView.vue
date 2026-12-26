<script setup lang="ts">
import { ClipboardAddon } from '@xterm/addon-clipboard'
import { FitAddon } from '@xterm/addon-fit'
import { Unicode11Addon } from '@xterm/addon-unicode11'
import { WebglAddon } from '@xterm/addon-webgl'
import { WebLinksAddon } from '@xterm/addon-web-links'
import { Terminal } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { api, terminalUrl, type Modifier, type TerminalSettings } from '../api'
import AppIcon from '../components/AppIcon.vue'
import WithBannerChips from '../components/WithBannerChips.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import CacheAge from '../components/CacheAge.vue'
import AutoYesToggle from '../components/AutoYesToggle.vue'
import KeepWarmToggle from '../components/KeepWarmToggle.vue'
import ContextMeter from '../components/ContextMeter.vue'
import AgentActions from '../components/AgentActions.vue'
import ApprovalRequests from '../components/ApprovalRequests.vue'
import DropdownMenu from '../components/DropdownMenu.vue'
import TerminalButton from '../components/TerminalButton.vue'
import JogScroller from '../components/JogScroller.vue'
import KeyBar from '../components/KeyBar.vue'
import AnswersFeed from '../components/AnswersFeed.vue'
import MessageInput from '../components/MessageInput.vue'
import { useDismiss } from '../composables/useDismiss'
import { onLongPress } from '../composables/useLongPress'
import { registerFileLinks } from '../composables/useFileLinks'
import { sessionName, useSessions } from '../composables/useSessions'
import { JOG_TRACK_WIDTH_PX, PHONE_WIDTH, TOUCH_FIRST } from '../device'
import { hexColor } from '../hexColor'
import { useCopyText } from '../composables/useCopyText'
import { useToast } from '../composables/useToast'
import {
  FONT_SAMPLE,
  TERMINAL_FONTS,
  type TerminalFont,
  useSettings,
  useTerminalView,
} from '../composables/useSettings'
import {
  COLUMN_CLOSE_EVENT,
  COLUMN_SWIPE_EVENT,
  focusApproval,
  listenForMenuKey,
} from '../columns'
import { ESC } from '../keyCatalog'
import { isRepeatedEscape } from '../escapeRepeat'
import { useTouchScroll } from '../composables/useTouchScroll'

const props = defineProps<{ id: string; embedded: boolean }>()

const SCROLLBACK_LINES = 5000
// Ctrl+letter is the letter's code minus 64 ('@'): Ctrl+C = 0x03.
const CTRL_OFFSET = 64
const CTRL_RANGE_END = 95

const router = useRouter()
const { t } = useI18n()
const toast = useToast()
const { sessions, refresh } = useSessions()

const container = ref<HTMLElement>()
const messageInput = ref<InstanceType<typeof MessageInput>>()
const settings = ref<TerminalSettings | null>(null)
const modifiers = ref(new Set<Modifier>())
const connected = ref(false)
// One font size for every terminal of this device (set in the settings menu).
const { lineHeight, fontSize, terminalFont, extraKeysVersion } = useSettings()
const terminalView = useTerminalView(props.id)

// Arranged anew (on this or another column of the device): fetch the keys again.
watch(extraKeysVersion, async () => {
  try {
    settings.value = await api.terminalSettings()
  } catch (error) {
    toast.error(error)
  }
})

// Plain-text view: the canvas terminal cannot be selected on a phone, ordinary text can.
const plainText = ref<string | null>(null)
const plainTextBox = ref<HTMLElement>()

async function showPlainText(): Promise<void> {
  try {
    plainText.value = (await api.sessionText(props.id)).text
    await nextTick()
    // Newest output is at the end.
    plainTextBox.value?.scrollTo({ top: plainTextBox.value.scrollHeight })
  } catch (error) {
    toast.error(error)
  }
}

const copyText = useCopyText()

function copyPlainText(): Promise<void> {
  return plainText.value === null ? Promise.resolve() : copyText(plainText.value, t('terminal.copied'))
}

const session = computed(() => sessions.value.find((candidate) => candidate.id === props.id))
// The answers lie over the terminal, which stays as it is underneath (no resize when switching back).
const answersShown = computed(() => terminalView.value === 'answers' && session.value !== undefined && !session.value.terminal)
const name = computed(() => (session.value ? sessionName(session.value) : props.id))

// A workspace column on a phone has no tab of its own: the bar names it and closes it.
const phone = ref(PHONE_WIDTH.matches)
const followPhoneWidth = (event: MediaQueryListEvent): void => {
  phone.value = event.matches
}
PHONE_WIDTH.addEventListener('change', followPhoneWidth)
const ownTab = computed(() => !props.embedded || phone.value)
const actionsOpen = ref(false)
const actionsMenu = ref<HTMLElement>()
useDismiss(actionsMenu, () => actionsOpen.value, () => (actionsOpen.value = false))
const actionClass = computed(() =>
  phone.value
    ? 'flex w-full items-center gap-2 rounded-md px-3 py-2 text-left text-sm text-soft hover:bg-raised'
    : 'btn-icon',
)

// As in the terminal: with a mouse, a click into the answers gives the focus to the message
// field (text marked stays marked, so Ctrl+C copies it). Not on touch screens: the on-screen
// keyboard would rise at once.
// A plain terminal is typed into directly (history with the arrow keys, completion with Tab, a
// word begun and finished there); an agent's input goes through our message field, where
// dictation tools work. The message field of a plain terminal stays for longer texts.
const directTyping = computed(() => session.value?.terminal === true)

function focusInput(): void {
  if (directTyping.value) terminal.focus()
  else messageInput.value?.focus()
}

// The on-screen keyboard (touch screens) comes only when asked for with the keyboard button: a
// tap into the terminal focuses it, so the extra keys work, without the keyboard rising over it.
// For a plain terminal the keyboard types into the terminal itself (history, completion), for an
// agent into our message field. It is up while the focus is in a field that takes typing.
const keyboardUp = ref(false)

function syncKeyboardUp(): void {
  const field = document.activeElement
  keyboardUp.value = (field instanceof HTMLTextAreaElement || field instanceof HTMLInputElement) && field.inputMode !== 'none'
  // The terminal's input field takes typing only while the keyboard was asked for.
  if (!keyboardUp.value && TOUCH_FIRST.matches) terminal.textarea?.setAttribute('inputmode', 'none')
}

function toggleKeyboard(): void {
  if (keyboardUp.value) {
    ;(document.activeElement as HTMLElement | null)?.blur()
    return
  }
  if (!directTyping.value) {
    messageInput.value?.focus()
    return
  }
  const input = terminal.textarea
  if (!input) return
  // Focused again after the change, so Android raises the keyboard for it.
  input.blur()
  input.setAttribute('inputmode', 'text')
  terminal.focus()
}

function focusFieldAfterClick(event: PointerEvent): void {
  if (TOUCH_FIRST.matches || (event.target as Element).closest('button, a, input, select, textarea')) return
  if (window.getSelection()?.isCollapsed === false) return
  messageInput.value?.focus()
}

watch(terminalView, async () => {
  await nextTick()
  if (!TOUCH_FIRST.matches) focusInput()
})

// On its own page the Menu key (or Shift+F10) brings the keyboard to the agent's permission
// request; in a workspace column the workspace does it for all its columns (useWorkspaceKeys).
function goToApproval(): void {
  if (!focusApproval(document)) toast.info(t('approval.noneWaiting'))
}
const stopListeningForMenuKey = props.embedded ? undefined : listenForMenuKey(window, goToApproval)

function closeColumn(): void {
  window.dispatchEvent(new CustomEvent(COLUMN_CLOSE_EVENT))
}

// Stopping ends the agent and the terminal session that hosts it; this view has nothing left
// to show then: its workspace column closes, otherwise the agent list opens.
const stopping = ref(false)

async function stop(): Promise<void> {
  stopping.value = false
  try {
    await api.stopSession(props.id)
    await refresh()
  } catch (error) {
    toast.error(error)
    return
  }
  if (props.embedded) closeColumn()
  else void router.push('/sessions')
}

// xterm.js draws on a canvas and takes its colours as values: they come from the theme (theme.css).
// As #rrggbb: a modern browser gets them from the build as lab(), and with that the GPU renderer
// fails at the first shade character (░▒▓) and leaves the rest of the screen blank (21.12.2026).
const themeStyle = getComputedStyle(document.documentElement)
const themeColor = (name: string) => hexColor(themeStyle.getPropertyValue(`--color-${name}`).trim())

const terminal = new Terminal({
  fontSize: fontSize.value,
  lineHeight: lineHeight.value,
  fontFamily: TERMINAL_FONTS[terminalFont.value],
  cursorBlink: true,
  scrollback: SCROLLBACK_LINES,
  // The unicode API of the addon below is still marked as proposed.
  allowProposedApi: true,
  theme: {
    background: themeColor('page'),
    foreground: themeColor('bright'),
    cursor: themeColor('accent-500'),
    selectionBackground: themeColor('accent-900'),
  },
})
const fit = new FitAddon()
terminal.loadAddon(fit)
// Plain web addresses in the output become links (Claude's own OSC 8 links work without it).
terminal.loadAddon(new WebLinksAddon())
// Files and folders the agent mentions open with a click (only those that exist).
registerFileLinks(terminal, router, () => session.value?.path)
// What an agent copies (OSC 52, e.g. Claude Code's copy) lands in the browser's clipboard.
terminal.loadAddon(new ClipboardAddon())

/** Text marked in the terminal (Shift and drag: past tmux, which takes the plain drag for
 * scrolling) into the clipboard. */
function copyMarked(): void {
  if (terminal.hasSelection()) void copyText(terminal.getSelection(), t('terminal.copied'))
}

// Ctrl+C with text marked copies it, as in a desktop terminal, instead of interrupting the agent;
// without a mark it stays the interrupt.
terminal.attachCustomKeyEventHandler((event) => {
  const copy = event.ctrlKey && !event.altKey && !event.metaKey && event.key.toLowerCase() === 'c'
  if (!copy || !terminal.hasSelection()) return true
  if (event.type === 'keydown') {
    copyMarked()
    terminal.clearSelection()
  }
  event.preventDefault()
  return false
})
// Emoji are two cells wide in the agents' output; xterm's default (Unicode 6) counts one and
// shifts every following character.
terminal.loadAddon(new Unicode11Addon())
terminal.unicode.activeVersion = '11'
let socket: WebSocket | null = null
const resizeObserver = new ResizeObserver(() => fit.fit())

// Scrolling: the agents run full screen and catch the mouse themselves (Claude Code scrolls one
// line per wheel report), and browsers report a wheel notch in different sizes (Firefox lines,
// Chrome pixels), which xterm.js turns into different numbers of reports. So every notch and
// every swipe step becomes exactly the user's number of single-line wheel events.
const { scrollLines } = useSettings()

// Settings changed here or in another column take effect at once.
watch([fontSize, lineHeight, terminalFont], async ([size, height, font]) => {
  await loadFont(font, size)
  terminal.options.fontSize = size
  terminal.options.lineHeight = height
  terminal.options.fontFamily = TERMINAL_FONTS[font]
  fit.fit()
})

/** xterm.js measures the characters once: the font must be loaded before it does. */
async function loadFont(font: TerminalFont, size: number): Promise<void> {
  // The GPU renderer keeps each drawn glyph: a symbol drawn before its font arrived would
  // stay a box, so the fonts load (for their symbols too) before the terminal draws.
  await document.fonts.load(`${size}px ${TERMINAL_FONTS[font]}`, FONT_SAMPLE)
}
// Events dispatched here pass the wheel handler below untouched.
const ownWheelEvents = new WeakSet<Event>()

/** Scroll by single-line wheel events; x and y place them on the terminal. */
function scrollLinesBy(lines: number, x: number, y: number): void {
  const element = terminal.element
  if (!element) return
  for (let index = 0; index < Math.abs(lines); index++) {
    const event = new WheelEvent('wheel', {
      deltaY: Math.sign(lines),
      deltaMode: WheelEvent.DOM_DELTA_LINE,
      clientX: x,
      clientY: y,
      bubbles: true,
      cancelable: true,
    })
    ownWheelEvents.add(event)
    element.dispatchEvent(event)
  }
}

/** A wheel notch or swipe step scrolls the user's number of lines. */
function scrollTerminal(steps: number, x: number, y: number): void {
  scrollLinesBy(steps * scrollLines.value, x, y)
}

/** The jog scroller sends lines directly; they land in the middle of the terminal. */
function onJog(lines: number): void {
  const box = container.value?.getBoundingClientRect()
  if (box) scrollLinesBy(lines, box.left + box.width / 2, box.top + box.height / 2)
}

function onWheel(event: WheelEvent): void {
  if (ownWheelEvents.has(event) || event.deltaY === 0) return
  event.preventDefault()
  event.stopPropagation()
  scrollTerminal(Math.sign(event.deltaY), event.clientX, event.clientY)
}

// xterm.js does not pass finger swipes on, so swipes (and their glide after a flick) become
// wheel events too. Taps stay untouched.
// In a workspace column, a sideways swipe brings the neighbouring column (WorkspaceView).
const touchScroll = useTouchScroll(
  scrollTerminal,
  props.embedded
    ? (direction) => window.dispatchEvent(new CustomEvent(COLUMN_SWIPE_EVENT, { detail: direction }))
    : undefined,
)

function send(message: object): void {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message))
}

// When the last Esc went to an agent (not to a plain terminal, where a double Esc means its own).
let lastEscapeAt: number | null = null
const isPlainTerminal = computed(() => sessions.value.find((session) => session.id === props.id)?.terminal === true)

function sendInput(data: string): void {
  if (data === ESC && !isPlainTerminal.value) {
    const now = performance.now()
    if (isRepeatedEscape(lastEscapeAt, now)) return
    lastEscapeAt = now
  }
  send({ type: 'input', data })
}

/** Apply latched Ctrl/Alt to the next input, then release them (Termux-style). */
function withModifiers(data: string): string {
  let result = data
  if (modifiers.value.has('ctrl') && data.length === 1) {
    const code = data.toUpperCase().charCodeAt(0)
    if (code >= CTRL_OFFSET && code <= CTRL_RANGE_END) result = String.fromCharCode(code - CTRL_OFFSET)
  }
  if (modifiers.value.has('alt')) result = ESC + result
  modifiers.value = new Set()
  return result
}

function toggleModifier(modifier: Modifier): void {
  const next = new Set(modifiers.value)
  if (next.has(modifier)) next.delete(modifier)
  else next.add(modifier)
  modifiers.value = next
}

/** A text key: typed and submitted by the server, as a message from the input field. */
function submitText(text: string): void {
  api.sendMessage(props.id, text).catch(toast.error)
}


const NORMAL_CLOSURE = 1000
const FIRST_APPLICATION_CODE = 4000
const RECONNECT_MILLISECONDS = 2000
const reconnecting = ref(false)
let reconnectTimer: number | undefined
let unmounted = false

function connect(): void {
  window.clearTimeout(reconnectTimer)
  socket = new WebSocket(terminalUrl(props.id, terminal.cols, terminal.rows))
  socket.binaryType = 'arraybuffer'
  socket.onopen = () => {
    connected.value = true
    reconnecting.value = false
    // The terminal may have been fitted again while the socket was still connecting (the layout
    // settles after the first fit), and send() drops that resize. tmux would then draw for the
    // size in the address: with one row too many, the browser scrolls a line at the full redraw
    // and every later update lands one row too low.
    send({ type: 'resize', cols: terminal.cols, rows: terminal.rows })
    // An agent's typing goes to our input field first: dictation tools work there, not in the
    // terminal's own input; a plain terminal is typed into directly. In the workspace only the
    // active column takes the focus. Not on touch screens: the focus would raise the on-screen
    // keyboard at once (a tap into the field does).
    if (!TOUCH_FIRST.matches && (!props.embedded || window.frameElement?.getAttribute('data-active') === 'true')) {
      focusInput()
    }
  }
  socket.onmessage = (event: MessageEvent<ArrayBuffer>) => terminal.write(new Uint8Array(event.data))
  socket.onclose = (event: CloseEvent) => {
    connected.value = false
    // Closed on purpose by the server: the session ended (1000) or may not be shown (4000 and
    // up, see api.py). Anything else means the connection went away while the agent runs on,
    // e.g. Agent-Orc restarted after an update (1012, terminal.py) or a lost network: then it
    // comes back by itself.
    if (!unmounted && event.code !== NORMAL_CLOSURE && event.code < FIRST_APPLICATION_CODE) {
      reconnecting.value = true
      reconnectTimer = window.setTimeout(connect, RECONNECT_MILLISECONDS)
    }
  }
}

terminal.onData((data) => sendInput(withModifiers(data)))
terminal.onResize(({ cols, rows }) => send({ type: 'resize', cols, rows }))

onMounted(async () => {
  try {
    settings.value = await api.terminalSettings()
  } catch (error) {
    toast.error(error)
  }
  if (!container.value) return
  await loadFont(terminalFont.value, fontSize.value)
  terminal.open(container.value)
  // A tap into the terminal (e.g. on Claude Code's "jump to bottom") makes xterm.js focus its
  // hidden input, and the on-screen keyboard rises for it, without our input field and extra
  // keys. Typing goes through our field; a hardware keyboard still reaches this input.
  if (TOUCH_FIRST.matches) terminal.textarea?.setAttribute('inputmode', 'none')
  // With a mouse, a click into an agent's terminal gives the focus back to our field once it is
  // let go (dictation tools double words in the terminal's own input); with text marked it
  // stays, so Ctrl+C copies it. A plain terminal keeps the focus where it was clicked.
  else {
    container.value.addEventListener('pointerup', () => {
      // Marked text goes to the clipboard as the mouse is let go, as in Linux terminals.
      copyMarked()
      if (!directTyping.value && !terminal.hasSelection()) messageInput.value?.focus()
    })
  }
  // The GPU renderer draws box and block characters itself (customGlyphs), so the agents'
  // frames stay closed with any font and line spacing; the DOM renderer takes them from the
  // font. If the browser takes the graphics context away (driver reset, too many contexts),
  // xterm.js advises dropping the addon: the terminal then draws with its DOM renderer again.
  const webgl = new WebglAddon()
  webgl.onContextLoss(() => webgl.dispose())
  terminal.loadAddon(webgl)
  fit.fit()
  resizeObserver.observe(container.value)
  // Capture phase: the notch is resized before xterm.js sees it.
  container.value.addEventListener('wheel', onWheel, { capture: true, passive: false })
  container.value.addEventListener('touchstart', touchScroll.onTouchStart, { passive: true })
  // Not passive: a swipe must not also scroll or zoom the page.
  container.value.addEventListener('touchmove', touchScroll.onTouchMove, { passive: false })
  container.value.addEventListener('touchend', touchScroll.onTouchEnd, { passive: true })
  // The terminal is drawn, not text, so the phone's own selection cannot reach it: a long press
  // opens the plain-text view, where it can.
  if (TOUCH_FIRST.matches) onLongPress(container.value, () => void showPlainText())
  connect()
})

// The focus has moved on only after a focusout event.
const syncKeyboardUpLater = (): void => void setTimeout(syncKeyboardUp)
document.addEventListener('focusin', syncKeyboardUp)
document.addEventListener('focusout', syncKeyboardUpLater)

onBeforeUnmount(() => {
  document.removeEventListener('focusin', syncKeyboardUp)
  document.removeEventListener('focusout', syncKeyboardUpLater)
  stopListeningForMenuKey?.()
  PHONE_WIDTH.removeEventListener('change', followPhoneWidth)
  unmounted = true
  window.clearTimeout(reconnectTimer)
  touchScroll.stopGlide()
  resizeObserver.disconnect()
  socket?.close()
  terminal.dispose()
})
</script>

<template>
  <!-- A size container, so the message field caps its height at a share of this view (cqh). -->
  <div class="flex h-full flex-col bg-page [container-type:size]">
    <!-- Compact buttons on phones, so name and all buttons fit in one row; in a column too narrow
         for the state and the buttons together (a long cache age) the buttons go to a second row
         instead of being cut off at the right. -->
    <header
      class="controls-zoom flex flex-wrap items-center gap-1 border-b border-line-strong px-1 py-1 max-md:[&_.btn-icon]:size-8"
    >
      <button
        v-if="!embedded"
        class="btn-icon"
        :aria-label="$t('terminal.back')"
        @click="router.push('/sessions')"
      >
        <AppIcon name="up" class="-rotate-90" />
      </button>
      <!-- State on the left, the buttons acting on the agent on the right. -->
      <ContextMeter
        v-if="session && session.context_tokens != null && session.context_percent != null"
        compact
        :tokens="session.context_tokens"
        :percent="session.context_percent"
        :handover-due="session.handover.due"
      />
      <!-- Embedded in the workspace, the column's tab names the agent already (not on phones). -->
      <!-- In the light bulb's amber, set off from the usage figure. -->
      <!-- Next to the context: how warm its prompt cache is (also in a workspace column without name). -->
      <CacheAge v-if="session?.running" :session="session" compact class="ml-2" />
      <KeepWarmToggle v-if="session?.running" :session="session" compact class="ml-1" />
      <AutoYesToggle v-if="session?.running" :session="session" compact class="ml-1" />
      <WithBannerChips class="ml-2">
        <h1 class="min-w-0 truncate font-semibold text-highlight-300">{{ ownTab ? name : '' }}</h1>
      </WithBannerChips>
      <!-- The agent's own terminal, or only what it answered (each agent keeps its own choice on this device). -->
      <div
        v-if="session && !session.terminal"
        class="flex shrink-0 overflow-hidden rounded-md border border-line-strong"
        role="group"
        :title="$t('answers.viewHint')"
      >
        <button
          class="flex size-8 items-center justify-center hover:bg-raised"
          :class="terminalView === 'terminal' ? 'bg-raised text-highlight-300' : 'text-dim'"
          :aria-label="$t('answers.terminal')"
          :title="$t('answers.terminal')"
          @click="terminalView = 'terminal'"
        >
          <AppIcon name="agents" class="size-4" />
        </button>
        <button
          class="flex size-8 items-center justify-center hover:bg-raised"
          :class="terminalView === 'answers' ? 'bg-raised text-highlight-300' : 'text-dim'"
          :aria-label="$t('answers.title')"
          :title="$t('answers.title')"
          @click="terminalView = 'answers'"
        >
          <AppIcon name="answers" class="size-4" />
        </button>
      </div>
      <!-- The actions: side by side on computers, behind ⋯ on phones so the name has room. -->
      <div ref="actionsMenu" class="relative ml-auto flex items-center">
        <button
          v-if="phone"
          class="btn-icon"
          :aria-label="$t('terminal.actions')"
          :title="$t('terminal.actions')"
          @click="actionsOpen = !actionsOpen"
        >
          <AppIcon name="more" />
        </button>
        <div
          v-if="!phone || actionsOpen"
          :class="
            phone
              ? 'card absolute top-full right-0 z-40 mt-1 flex w-60 flex-col p-1 shadow-xl'
              : 'flex items-center gap-1'
          "
        >
          <TerminalButton
            v-if="session && !session.terminal"
            :path="session.path"
            :agent-id="session.id"
            :button-class="actionClass"
            :with-label="phone"
          />
          <!-- The agent's project in the file view; in the workspace within the column (back
               returns). -->
          <RouterLink
            v-if="session"
            :to="{ path: '/files', query: { path: session.path } }"
            :class="actionClass"
            :aria-label="$t('terminal.files')"
            :title="$t('terminal.files')"
          >
            <AppIcon name="folder" /><span v-if="phone">{{ $t('terminal.files') }}</span>
          </RouterLink>
          <!-- What the agent changed; in the workspace it opens within the column (back returns). -->
          <RouterLink
            :to="`/changes/${encodeURIComponent(id)}`"
            :class="actionClass"
            :aria-label="$t('changes.open')"
            :title="$t('changes.open')"
          >
            <AppIcon name="diff" /><span v-if="phone">{{ $t('changes.button') }}</span>
          </RouterLink>
          <button
            :class="actionClass"
            :aria-label="$t('terminal.plainText')"
            :title="$t('terminal.plainText')"
            @click="((actionsOpen = false), showPlainText())"
          >
            <AppIcon name="copy" /><span v-if="phone">{{ $t('terminal.plainText') }}</span>
          </button>
          <!-- On phones the agent's own actions follow in this menu; on computers they have a
               menu of their own. An ended agent only offers to stop (remove) it. -->
          <template v-if="phone && session?.running">
            <hr class="my-1 border-line" />
            <AgentActions :session="session" @stop="((actionsOpen = false), (stopping = true))" @done="actionsOpen = false" />
          </template>
          <button
            v-else-if="!session?.running"
            :class="actionClass"
            :aria-label="$t('sessions.stop')"
            :title="$t('sessions.stop')"
            @click="((actionsOpen = false), (stopping = true))"
          >
            <AppIcon name="stop" /><span v-if="phone">{{ $t('sessions.stop') }}</span>
          </button>
        </div>
        <DropdownMenu v-if="!phone && session?.running" right panel-class="flex w-64 flex-col p-1">
          <template #trigger="{ toggle }">
            <button class="btn-icon" :aria-label="$t('terminal.actions')" :title="$t('terminal.actions')" @click="toggle">
              <AppIcon name="more" />
            </button>
          </template>
          <template #default="{ close }">
            <AgentActions :session="session" @stop="((stopping = true), close())" @done="close" />
          </template>
        </DropdownMenu>
      </div>
      <button v-if="embedded && phone" class="btn-icon" :aria-label="$t('workspace.close')" :title="$t('workspace.close')" @click="closeColumn">
        ×
      </button>
    </header>

    <ConfirmDialog
      v-if="stopping"
      :title="$t('sessions.stop')"
      :message="$t('sessions.confirmStop', { name })"
      :confirm-label="$t('sessions.stop')"
      danger
      @confirm="stop"
      @close="stopping = false"
    />

    <div v-if="plainText !== null" class="fixed inset-0 z-40 flex flex-col bg-page">
      <header class="flex items-center gap-2 border-b border-line-subtle px-2 py-1">
        <h2 class="flex-1 font-semibold">{{ $t('terminal.plainText') }}</h2>
        <button class="btn-primary min-h-10 px-3" @click="copyPlainText">{{ $t('terminal.copyAll') }}</button>
        <button class="btn-secondary min-h-10 px-3" @click="plainText = null">{{ $t('terminal.close') }}</button>
      </header>
      <pre
        ref="plainTextBox"
        class="flex-1 overflow-auto p-3 font-mono whitespace-pre-wrap break-words text-main select-text"
        :style="{ fontSize: `${fontSize}px` }"
        >{{ plainText }}</pre
      >
    </div>

    <div class="relative flex min-h-0 flex-1 pt-1 pl-1">
      <div ref="container" class="h-full min-w-0 flex-1 overflow-hidden" :class="{ 'terminal-covered': answersShown }" />
      <JogScroller :arrows="false" @scroll="onJog" />
      <div
        v-if="answersShown"
        class="absolute inset-0 z-10 flex flex-col bg-page"
        @pointerup="focusFieldAfterClick"
      >
        <AnswersFeed :session-id="id" />
      </div>
      <!-- Laid over the bottom edge, as far in as the answers (p-3), right above the input where
           the user answers, and clear of the jog strip, so nothing shifts when a request comes or
           goes; in every view and workspace column. -->
      <ApprovalRequests
        v-if="session"
        :session="session"
        :in-terminal="!answersShown"
        @leave="focusInput"
        class="absolute bottom-3 left-3 z-20 max-h-[60%] overflow-y-auto rounded-lg bg-page shadow-xl"
        :style="{ right: `calc(var(--spacing) * 3 + ${JOG_TRACK_WIDTH_PX}px)` }"
      />
      <div
        v-if="!connected"
        class="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-page/85"
      >
        <p class="text-soft">
          {{ $t(reconnecting ? 'terminal.reconnecting' : 'terminal.disconnected') }}
        </p>
        <button v-if="!reconnecting" class="btn-primary" @click="connect">{{ $t('terminal.reconnect') }}</button>
      </div>
    </div>

    <MessageInput ref="messageInput" :session-id="id" @escape="sendInput(ESC)" />

    <KeyBar
      v-if="settings"
      :rows="settings.keys"
      :active="modifiers"
      :keyboard-up="keyboardUp"
      @toggle-keyboard="toggleKeyboard"
      @send="(sequence) => sendInput(withModifiers(sequence))"
      @submit="submitText"
      @toggle="toggleModifier"
    />
  </div>
</template>
