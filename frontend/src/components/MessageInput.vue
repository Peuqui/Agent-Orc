<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api, ApiError } from '../api'
import { MESSAGE_FIELD_ATTRIBUTE } from '../columns'
import { useDictation } from '../composables/useDictation'
import { useHiddenAtOnce } from '../composables/useHiddenAtOnce'
import { appendDictated, draftOf, reloadDraft } from '../composables/useDrafts'
import { watchTranscriptions } from '../dictationHost'
import { useSessions } from '../composables/useSessions'
import { useSettings } from '../composables/useSettings'
import { useZoomFactor } from '../composables/useViewZoom'
import { attachInOrder } from '../attachInOrder'
import { pastedImages } from '../composables/usePastedImages'
import { useToast } from '../composables/useToast'
import { TOUCH_FIRST } from '../device'
import { isSendKey } from '../sendKey'
import AppIcon from './AppIcon.vue'
import { baseName, formatMoment } from '../format'
import AttachMenu from './AttachMenu.vue'
import DictationCancel from './DictationCancel.vue'
import DictationMic from './DictationMic.vue'
import DictationRetry from './DictationRetry.vue'
import PromptTemplates from './PromptTemplates.vue'

const props = defineProps<{ sessionId: string }>()
// Esc in the field goes to the agent, as the Esc of the extra keys: it interrupts it.
const emit = defineEmits<{ escape: [] }>()
const { zoomFactor, zoomStyle } = useZoomFactor()
// How far the field grows with a long text, in percent of the view's height: more of it than this
// pushes the conversation away; the rest of the text scrolls inside the field.
const FIELD_MAX_HEIGHT_PERCENT = 20

const toast = useToast()
const { sessions } = useSessions()
const { locale, t } = useI18n()
// A yes or no each: the sessions come anew every few seconds, and a new object would draw anew.
const busy = computed(() => sessions.value.find((session) => session.id === props.sessionId)?.busy === true)
const subagentsWorking = computed(() => sessions.value.find((session) => session.id === props.sessionId)?.subagents === true)
// Sent while the agent works: Claude queues it until the running step ends, which may take minutes;
// said here, as the field is empty at once and the message would seem lost (sent twice, 26.11.).
const queued = computed(() => sessions.value.find((session) => session.id === props.sessionId)?.queued ?? [])
// Open permission requests (see AgentSession.awaiting_answers); the card right above says so.
const awaiting = computed(() => sessions.value.find((session) => session.id === props.sessionId)?.awaiting_answers ?? 0)
// Typed and not found in the agent's conversation in time: never typed again by the server, so the
// user decides (a text delivered twice would be worse than one that must be sent again).
// Gone at the first tap: every further one would put the text into the field once more.
const { shown: undelivered, deal: dealWithUndelivered } = useHiddenAtOnce(
  () => sessions.value.find((session) => session.id === props.sessionId)?.undelivered ?? [],
)
const text = draftOf(props.sessionId)
const field = ref<HTMLTextAreaElement>()

const { dictationSendsAtOnce } = useSettings()
const dictation = reactive(useDictation(async (dictated, interrupted) => {
  appendDictated(props.sessionId, dictated)
  // Longer than the field is high: the end, where the new words are, stays in view.
  await nextTick()
  showEnd()
  // An interrupted dictation stays in the field: what was recognised before the error is for the user to check.
  if (dictationSendsAtOnce.value && !interrupted) {
    await submit()
    return
  }
  // Ready to send with Enter (or to correct), without clicking into the field first. Not on
  // touch screens: the focus would open the on-screen keyboard; there the send button is ready.
  if (TOUCH_FIRST.matches) return
  await nextTick()
  const input = field.value
  if (!input) return
  input.focus()
  input.setSelectionRange(input.value.length, input.value.length)
}, toast.error, props.sessionId))

function showEnd(): void {
  const input = field.value
  if (input) input.scrollTop = input.scrollHeight
}

defineExpose({ focus: () => field.value?.focus() })

// A dictation of this agent can run on after its field was gone (another workspace shown): shown
// again, the field says so and takes the text in once it is there (dictationHost.ts).
const transcribingElsewhere = ref(false)
let stopWatching: (() => void) | undefined
onMounted(() => {
  stopWatching = watchTranscriptions(props.sessionId, (running) => {
    if (transcribingElsewhere.value && !running) reloadDraft(props.sessionId)
    transcribingElsewhere.value = running
  })
})
onBeforeUnmount(() => stopWatching?.())

// Attaching a photo, screenshot or file: it is stored in the agent's folder, and its path goes
// into the text ("@path", as Claude Code reads files), where the question is added before sending.
const attaching = ref(false)
const uploading = ref(false)
/** An attached file as the user sees it: a small preview for pictures, the name otherwise. */
interface Attachment {
  path: string
  name: string
  /** Where the stored picture is served, so it shows again after a reload. */
  preview: string | null
}

// The agent gets the paths ("@path") only when the message is sent; until then the user sees
// previews, not cryptic paths. Like the unsent text they survive a reload, e.g. when the
// workspace shows another set of columns and this one is loaded again.
const attachmentsKey = `agent-orc-attachments:${props.sessionId}`
const attachments = ref<Attachment[]>(JSON.parse(sessionStorage.getItem(attachmentsKey) ?? '[]'))
watch(
  attachments,
  (current) => {
    if (current.length) sessionStorage.setItem(attachmentsKey, JSON.stringify(current))
    else sessionStorage.removeItem(attachmentsKey)
  },
  { deep: true },
)

async function attachFile(file: File): Promise<void> {
  uploading.value = true
  try {
    const { path } = await api.attach(props.sessionId, file)
    const preview = file.type.startsWith('image/') ? api.uploadUrl(props.sessionId, baseName(path)) : null
    attachments.value.push({ path, name: file.name, preview })
    field.value?.focus()
  } catch (error) {
    toast.error(error)
  } finally {
    uploading.value = false
  }
}

const templates = ref<InstanceType<typeof PromptTemplates>>()
/** The menu or the template list closes when the user turns elsewhere (AttachMenu). */
function closeMenus(): void {
  attaching.value = false
  if (templates.value) templates.value.open = false
}

/** The paperclip also closes the open template list, which has no button of its own. */
function toggleAttachMenu(): void {
  if (templates.value?.open) {
    templates.value.open = false
    return
  }
  attaching.value = !attaching.value
}

function showTemplates(): void {
  attaching.value = false
  void templates.value?.show()
}

/** A template goes into the field, after what is there already. */
function insertTemplate(template: string): void {
  text.value = text.value ? `${text.value}\n${template}` : template
  field.value?.focus()
}

/**
 * A picture pasted anywhere on the page (e.g. a screenshot from the clipboard) is attached,
 * also while the terminal has the focus; text is pasted as usual.
 */
function onPaste(event: ClipboardEvent): void {
  const images = pastedImages(event)
  if (images.length === 0) return
  // Before the terminal sees it, which would paste nothing useful.
  event.preventDefault()
  event.stopPropagation()
  void attachInOrder(images, attachFile)
}

/**
 * Files dragged onto the page are attached, in the terminal view and the answers alike (without
 * this the browser would open the file in a tab). Only real files count, not what is dragged
 * inside the app (a path from the file list).
 */
const draggingFiles = ref(false)
// While a file is over this window `dragover` keeps coming; when it stops (the file moved on to
// another column, whose window gets the events then; `dragleave` does not tell reliably across
// windows) the notice goes away by itself.
const DRAG_IDLE_MILLISECONDS = 400
let dragIdle: number | undefined

function isFileDrag(event: DragEvent): boolean {
  return event.dataTransfer?.types.includes('Files') ?? false
}

function onDragOver(event: DragEvent): void {
  if (!isFileDrag(event)) return
  event.preventDefault()
  draggingFiles.value = true
  window.clearTimeout(dragIdle)
  dragIdle = window.setTimeout(() => (draggingFiles.value = false), DRAG_IDLE_MILLISECONDS)
}

// Leaving the window: the pointer goes to nothing (inside it, from one element to another, it
// goes to the next one).
function onDragLeave(event: DragEvent): void {
  if (event.relatedTarget === null) draggingFiles.value = false
}

function onDrop(event: DragEvent): void {
  window.clearTimeout(dragIdle)
  draggingFiles.value = false
  if (!isFileDrag(event)) return
  event.preventDefault()
  event.stopPropagation()
  void attachInOrder([...(event.dataTransfer?.files ?? [])], attachFile)
}

// Capture phase: the terminal handles pastes and drops into itself and would stop them.
onMounted(() => {
  window.addEventListener('paste', onPaste, true)
  window.addEventListener('dragover', onDragOver, true)
  window.addEventListener('dragleave', onDragLeave, true)
  window.addEventListener('drop', onDrop, true)
})
onBeforeUnmount(() => {
  window.clearTimeout(dragIdle)
  window.removeEventListener('paste', onPaste, true)
  window.removeEventListener('dragover', onDragOver, true)
  window.removeEventListener('dragleave', onDragLeave, true)
  window.removeEventListener('drop', onDrop, true)
})

function removeAttachment(index: number): void {
  attachments.value.splice(index, 1)
}

const placeholder = computed(() => {
  if (dictation.state === 'transcribing' || transcribingElsewhere.value) return 'dictation.transcribing'
  if (awaiting.value === 0) return 'terminal.placeholder'
  return awaiting.value === 1 ? 'terminal.answerPlaceholder' : 'terminal.lockedPlaceholder'
})
const sendable = computed(() => awaiting.value < 2 && (text.value !== '' || attachments.value.length > 0))

// A request stopped before its answer began: Claude puts it back into the terminal's input field,
// the server moves it out, and one page takes it into this field (not a page nobody looks at).
const takenBack = computed(() => sessions.value.find((session) => session.id === props.sessionId)?.taken_back ?? null)

/** The text put into the field, or false if there is none (left) for this page. */
async function claimTakenBack(): Promise<boolean> {
  if (takenBack.value === null || document.visibilityState !== 'visible') return false
  return takeIntoField()
}

async function takeIntoField(): Promise<boolean> {
  try {
    const { text: returned } = await api.claimTakenBack(props.sessionId)
    if (returned === null) return false
    text.value = [returned, text.value].filter((part) => part !== '').join('\n')
    return true
  } catch (error) {
    toast.error(error)
    return false
  }
}

async function announceTakenBack(): Promise<void> {
  if (await claimTakenBack()) toast.info(t('terminal.takenBack'))
}

watch(takenBack, () => void announceTakenBack(), { immediate: true })
onMounted(() => document.addEventListener('visibilitychange', announceTakenBack))
onBeforeUnmount(() => document.removeEventListener('visibilitychange', announceTakenBack))

async function submit(): Promise<void> {
  if (!sendable.value) return
  const sent = { text: text.value, attachments: attachments.value }
  const mentions = sent.attachments.map((attachment) => `@${attachment.path}`)
  attachments.value = []
  text.value = ''
  try {
    await api.sendMessage(props.sessionId, [...mentions, sent.text].filter((part) => part !== '').join(' '))
  } catch (error) {
    // Not lost: back into the field, before what was typed meanwhile.
    text.value = [sent.text, text.value].filter((part) => part !== '').join(' ')
    attachments.value = [...sent.attachments, ...attachments.value]
    toast.error(error)
    // Refused because the request before this one had come back: both now stand in the field.
    if (error instanceof ApiError && error.code === 'TakenBackError') await takeIntoField()
  }
}

async function dropUndelivered(id: string, intoField: boolean): Promise<void> {
  const lost = undelivered.value.find((entry) => entry.id === id)
  if (!lost) return
  if (!(await dealWithUndelivered(id, () => api.dropUndelivered(props.sessionId, id)))) return
  // Before what is in the field, as when sending fails.
  if (intoField) text.value = [lost.text, text.value].filter((part) => part !== '').join(' ')
}

function onKeydown(event: KeyboardEvent): void {
  // Esc means nothing in the field itself; it still closes an open menu here and cancels a
  // composition of the on-screen keyboard (IME), so then it stays with them.
  if (event.key === 'Escape' && !event.isComposing && !attaching.value && !templates.value?.open) {
    event.preventDefault()
    emit('escape')
    return
  }
  if (isSendKey(event)) {
    event.preventDefault()
    void submit()
  }
}
</script>

<template>
  <!-- Over the whole page while files are dragged onto it. -->
  <div
    v-if="draggingFiles"
    class="pointer-events-none fixed inset-0 z-50 flex items-center justify-center border-4 border-dashed border-accent-400 bg-page/70 p-4 text-center text-lg font-semibold"
  >
    {{ $t('attach.drop') }}
  </div>
  <div class="border-t border-line-subtle">
  <p v-if="queued.length" class="line-clamp-2 px-2 pt-1 text-xs break-words text-highlight-200" :style="zoomStyle">
    {{ $t('terminal.queued', { count: queued.length, since: formatMoment(new Date(queued[0].time), locale), text: queued[0].text }, queued.length) }}
  </p>
  <div
    v-for="lost in undelivered"
    :key="lost.id"
    class="mx-2 mt-1 flex flex-wrap items-center gap-2 rounded-md border border-highlight-700 bg-highlight-950/40 px-2 py-1 text-xs text-highlight-200"
    :style="zoomStyle"
  >
    <p class="line-clamp-2 min-w-0 flex-1 break-words">
      {{ $t('terminal.undelivered', { since: formatMoment(new Date(lost.time), locale), text: lost.text }) }}
    </p>
    <button type="button" class="btn-secondary btn-small" @click="dropUndelivered(lost.id, true)">{{ $t('terminal.undeliveredToField') }}</button>
    <button type="button" class="btn-secondary btn-small" @click="dropUndelivered(lost.id, false)">{{ $t('terminal.undeliveredDiscard') }}</button>
  </div>
  <div v-if="attachments.length" class="flex flex-wrap gap-2 px-2 pt-2">
    <div v-for="(attachment, index) in attachments" :key="attachment.path" class="relative" :title="attachment.name">
      <img
        v-if="attachment.preview"
        :src="attachment.preview"
        :alt="attachment.name"
        class="size-14 rounded-md border border-line-strong object-cover"
      />
      <div
        v-else
        class="flex h-14 max-w-40 items-center gap-1.5 rounded-md border border-line-strong bg-panel px-2 text-xs text-soft"
      >
        <AppIcon name="file" /><span class="truncate">{{ attachment.name }}</span>
      </div>
      <button
        type="button"
        class="absolute -top-1.5 -right-1.5 flex size-5 items-center justify-center rounded-full bg-page text-xs text-soft ring-1 ring-line-strong hover:text-on-color"
        :aria-label="$t('attach.remove')"
        :title="$t('attach.remove')"
        @click="removeAttachment(index)"
      >
        ×
      </button>
    </div>
  </div>
  <!-- Scaled with the views' font size, like the answers above it. -->
  <form class="flex items-end gap-1 p-1" :style="zoomStyle" @submit.prevent="submit">
    <DictationRetry :dictation="dictation" />
    <!-- While a dictation is taken in, on a touch screen: the paperclip's place throws it away. -->
    <DictationCancel v-if="TOUCH_FIRST.matches && dictation.active" :dictation="dictation" />
    <AttachMenu
      v-else
      :open="attaching"
      :extra-open="Boolean(templates?.open)"
      :busy="uploading"
      @toggle="toggleAttachMenu"
      @close="closeMenus"
      @files="(files) => attachInOrder(files, attachFile)"
    >
      <button type="button" class="flex items-center gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-raised" @click="showTemplates">
        <AppIcon name="template" />{{ $t('templates.title') }}
      </button>
      <template #popup><PromptTemplates ref="templates" @insert="insertTemplate" /></template>
    </AttachMenu>
    <!-- While the agent works, or only its subagents do, a small spinner at the lower right of the
         microphone, which sits higher than the field and leaves room there: in every view, without
         taking room in a toolbar. -->
    <span class="relative flex">
      <DictationMic :dictation="dictation" />
      <span
        v-if="busy || subagentsWorking"
        class="flex size-4 items-center justify-center rounded-full bg-page"
        :class="dictation.microphone ? 'pointer-events-none absolute right-0 bottom-0' : 'mx-1 self-center'"
        role="status"
        :aria-label="$t(busy ? 'sessions.working' : 'sessions.subagentsWorking')"
        :title="$t(busy ? 'sessions.working' : 'sessions.subagentsWorking')"
      >
        <span class="size-3 animate-tick rounded-full border-2 border-working border-t-transparent" aria-hidden="true" />
      </span>
    </span>
    <!-- Grows with its content up to a share of the view (cqh is not zoomed, hence the division), so a long dictation can be read before sending. -->
    <div class="relative flex min-w-0 flex-1">
      <textarea
        ref="field"
        v-model="text"
        :[MESSAGE_FIELD_ATTRIBUTE]="''"
        class="input min-h-10 w-full resize-none py-2 pr-10 field-sizing-content"
        :class="{ 'border-highlight-500': awaiting }"
        :style="{ maxHeight: `calc(${FIELD_MAX_HEIGHT_PERCENT}cqh / ${zoomFactor})` }"
        :placeholder="$t(placeholder)"
        enterkeyhint="send"
        @keydown="onKeydown"
      />
      <!-- Only while there is text: empties the field with one tap. The mousedown stays off the button, so the focus (and
           on a touch screen the keyboard) stays where it was. -->
      <button
        v-if="text !== ''"
        type="button"
        class="absolute top-0 right-0 flex size-10 items-center justify-center text-2xl text-soft hover:text-on-color"
        :aria-label="$t('terminal.clearField')"
        :title="$t('terminal.clearField')"
        @mousedown.prevent
        @click="text = ''"
      >
        ×
      </button>
    </div>
    <button
      type="submit"
      class="btn-primary ml-1.5 size-10 px-0"
      :disabled="!sendable"
      :aria-label="$t('terminal.send')"
      :title="$t('terminal.send')"
    >
      <AppIcon name="send" />
    </button>
  </form>
  </div>
</template>
