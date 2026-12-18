<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { Dictation } from '../composables/useDictation'
import { TOUCH_FIRST } from '../device'
import DictationBadge, { type BadgePhase } from './DictationBadge.vue'
import { dictationPointer } from '../dictationPointer'

// The microphone; on a touch screen as large as the field and the buttons beside it (40 px), so the row keeps
// their height. Where the STT-Suite listens (CPU or GPU) and whether a
// dictation goes to the agent at once are set in the settings menu; only the GPU is shown here, as a small
// mark, since it is the exception. With the browser chosen, or without a service, it listens through the browser.
// The button is the STT-Suite's badge, without a background of its own (also under the pointer), which shows how
// the dictation stands (ready, taking speech in, transcribing); with a mouse it goes along with the pointer, too,
// anywhere in the tab (dictationPointer.ts). A running dictation is thrown away with Escape (on a touch screen:
// DictationCancel).
const props = defineProps<{ dictation: Dictation }>()
const busy = computed(() => props.dictation.state === 'transcribing')
const shown = computed(() => props.dictation.active || busy.value)
const phase = computed<BadgePhase>(() => (props.dictation.active ? 'listening' : busy.value ? 'transcribing' : 'ready'))
// The GPU is shown while a GPU holds a model that the dictation may use: with GPU the service's own machine's, with
// automatic any machine's (dictationOnGpu); its look (the plate, grey while it is transcribed) is the STT-Suite's
// source for the button (assets/dictation-badge/badge.css). The badge stands 2 px inside the button, so the mark
// overlaps only the badge's corner.
const onGpu = computed(() => props.dictation.onGpu)
const pointer = dictationPointer()
// Where the pointer pressed the microphone: the badge starts there.
let pressedAt = { x: 0, y: 0 }
const microphoneButton = ref<HTMLButtonElement>()
const middle = (element: Element): { x: number; y: number } => {
  const box = element.getBoundingClientRect()
  return { x: box.left + box.width / 2, y: box.top + box.height / 2 }
}
// Shown again while its dictation runs (another view in between): the badge goes along again.
onMounted(() => {
  if (!shown.value || TOUCH_FIRST.matches || !microphoneButton.value) return
  pressedAt = middle(microphoneButton.value)
  pointer.set(props.dictation.active, pressedAt.x, pressedAt.y)
})
watch(shown, (now) => {
  if (TOUCH_FIRST.matches) return
  if (now) pointer.set(props.dictation.active, pressedAt.x, pressedAt.y)
  else pointer.set(null)
})
watch(
  () => props.dictation.active,
  (active) => shown.value && !TOUCH_FIRST.matches && pointer.set(active),
)
onBeforeUnmount(() => pointer.set(null))

function press(event: MouseEvent): void {
  // Pressed by a key (Enter, Space): no pointer position, so the button's middle.
  pressedAt = event.detail === 0 ? middle(event.currentTarget as HTMLElement) : { x: event.clientX, y: event.clientY }
  props.dictation.toggleMicrophone()
}
</script>

<template>
  <span v-if="dictation.microphone" class="relative flex">
    <button
      ref="microphoneButton"
      type="button"
      class="inline-flex items-center justify-center disabled:opacity-30"
      :class="TOUCH_FIRST.matches ? 'size-10' : 'size-11'"
      :disabled="busy"
      :aria-label="dictation.active ? $t('dictation.stop') : $t('dictation.start')"
      :title="dictation.active ? $t('dictation.stop') : $t('dictation.start')"
      @click="press"
    >
      <DictationBadge :phase="phase" :class="TOUCH_FIRST.matches ? 'size-9' : 'size-8'" />
    </button>
    <span v-if="onGpu" class="dictation-gpu" :class="{ transcribing: busy }" :title="$t('settings.dictationDeviceGpu')">GPU</span>
  </span>
</template>
