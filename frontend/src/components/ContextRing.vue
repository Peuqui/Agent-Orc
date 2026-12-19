<script setup lang="ts">
import { usageTone, type UsageLevel } from '../usage'

// Context usage as a small ring that fills clockwise from 0 to 100 % (like Claude Code's,
// but visible from the start).
// With `elapsed` (an account limit) the time over runs in green below the usage in red: green
// shows only as long as it is ahead, i.e. the limit lasts.
/** Both 0 to 100. */
const props = defineProps<{ percent: number; level: UsageLevel; elapsed?: number }>()

const RADIUS = 7
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

const arc = (percent: number) => (Math.min(100, percent) / 100) * CIRCUMFERENCE
</script>

<template>
  <svg class="size-4 shrink-0 -rotate-90" viewBox="0 0 18 18" aria-hidden="true">
    <circle cx="9" cy="9" :r="RADIUS" fill="none" stroke-width="3" class="stroke-line" />
    <circle
      v-if="elapsed !== undefined"
      cx="9"
      cy="9"
      :r="RADIUS"
      fill="none"
      stroke-width="3"
      class="stroke-ok-400"
      :stroke-dasharray="`${arc(elapsed)} ${CIRCUMFERENCE}`"
    />
    <circle
      cx="9"
      cy="9"
      :r="RADIUS"
      fill="none"
      stroke-width="3"
      :class="elapsed === undefined ? usageTone(level).ring : 'stroke-accent-500'"
      :stroke-dasharray="`${arc(percent)} ${CIRCUMFERENCE}`"
    />
  </svg>
</template>
