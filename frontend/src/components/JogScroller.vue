<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import { JOG_TRACK_WIDTH_PX } from '../device'
import { useJog } from '../jog/useJog'

// Fast scrolling for a history whose length nobody outside the agent knows (Claude Code keeps
// it itself, full screen): a grip that scrolls while it is pulled away from the middle (the
// mechanics are the shared ones in jog/useJog.ts), with an arrow above it to the start and one
// below it to the end. A touch anywhere on the track grabs the grip, so the track is wide (a
// finger needs about 40 px, and the phones' own edge gesture eats the outermost ones; see
// JOG_TRACK_WIDTH_PX); the arrows are as wide and tall enough to hit. With a mouse the track is
// narrower, the pills keep their length.
const { arrows = true } = defineProps<{
  /** The arrow to the end is lit: below the view waits something the reader has not seen. */
  newBelow?: boolean
  /** Without the arrows: where nobody outside knows the start and the end (the terminal, whose
   * history Claude Code keeps itself, full screen), they could do nothing. */
  arrows?: boolean
}>()
const emit = defineEmits<{ scroll: [lines: number]; top: []; end: [] }>()

const track = ref<HTMLElement>()
const { offset, pulling, onPointerDown, onPointerMove, stop } = useJog(track, (lines) => emit('scroll', lines))
onBeforeUnmount(stop)

// The triangle in whole pixels with even room on every side (the border is 1 px): a half pixel left
// blurs it off the middle.
const triangleWidth = JOG_TRACK_WIDTH_PX - 6
const triangleHeight = 2 * Math.round((triangleWidth * 0.85) / 2)
const upPath = `M${triangleWidth / 2} 0 ${triangleWidth} ${triangleHeight}H0Z`
const downPath = `M0 0H${triangleWidth}L${triangleWidth / 2} ${triangleHeight}Z`
</script>

<template>
  <div class="flex shrink-0 flex-col" :style="{ width: `${JOG_TRACK_WIDTH_PX}px` }">
    <button
      v-if="arrows"
      type="button"
      class="mb-1 flex h-10 w-full shrink-0 items-center justify-center rounded-full border border-line-strong bg-raised-strong text-dim hover:text-main"
            :title="$t('terminal.jogTop')"
      :aria-label="$t('terminal.jogTop')"
      @click="emit('top')"
    >
      <svg :width="triangleWidth" :height="triangleHeight" :viewBox="`0 0 ${triangleWidth} ${triangleHeight}`" aria-hidden="true"><path :d="upPath" fill="currentColor" /></svg>
    </button>
    <div
      ref="track"
      class="relative min-h-0 flex-1 cursor-ns-resize touch-none select-none"
      :title="$t('terminal.jog')"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="stop"
      @pointercancel="stop"
    >
      <div class="absolute inset-y-2 left-1/2 w-0.5 -translate-x-1/2 rounded-full bg-raised" />
      <div
        class="absolute top-1/2 left-1/2 h-12 w-full -translate-x-1/2 -translate-y-1/2 rounded-full border border-line-strong bg-raised-strong"
        :class="{ 'border-highlight-300 bg-highlight-300/30': pulling }"
        :style="{ marginTop: `${offset}px` }"
      />
    </div>
    <button
      v-if="arrows"
      type="button"
      class="mt-1 flex h-10 w-full shrink-0 items-center justify-center rounded-full border"
      :class="newBelow ? 'border-accent-600 bg-accent-600 text-on-color hover:bg-accent-500' : 'border-line-strong bg-raised-strong text-dim hover:text-main'"
            :title="$t('terminal.jogEnd')"
      :aria-label="$t('terminal.jogEnd')"
      @click="emit('end')"
    >
      <svg :width="triangleWidth" :height="triangleHeight" :viewBox="`0 0 ${triangleWidth} ${triangleHeight}`" aria-hidden="true"><path :d="downPath" fill="currentColor" /></svg>
    </button>
  </div>
</template>
