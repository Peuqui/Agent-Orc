<script setup lang="ts">
import { computed } from 'vue'
import { paceSplit, usageTone, type UsageLevel } from '../usage'

// Context usage as a small ring that fills clockwise from 0 to 100 % (like Claude Code's,
// but visible from the start).
// With `elapsed` (an account limit) the fill is two-coloured: green as far as time has passed,
// red beyond, and a mark stands where time is.
/** Both 0 to 100. */
const props = defineProps<{ percent: number; level: UsageLevel; elapsed?: number }>()

const RADIUS = 7
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

const arc = (percent: number) => (percent / 100) * CIRCUMFERENCE
const split = computed(() => (props.elapsed === undefined ? null : paceSplit(props.percent, props.elapsed)))
</script>

<template>
  <svg class="size-4 shrink-0 -rotate-90" viewBox="0 0 18 18" aria-hidden="true">
    <circle cx="9" cy="9" :r="RADIUS" fill="none" stroke-width="3" class="stroke-line" />
    <circle
      cx="9"
      cy="9"
      :r="RADIUS"
      fill="none"
      stroke-width="3"
      :class="split ? 'stroke-ok-400' : usageTone(level).ring"
      :stroke-dasharray="`${arc(split ? split.within : percent)} ${CIRCUMFERENCE}`"
    />
    <template v-if="split">
      <circle
        v-if="split.ahead > 0"
        cx="9"
        cy="9"
        :r="RADIUS"
        fill="none"
        stroke-width="3"
        class="stroke-accent-500"
        :stroke-dasharray="`0 ${arc(split.within)} ${arc(split.ahead)} ${CIRCUMFERENCE}`"
      />
      <line x1="13.5" y1="9" x2="18" y2="9" stroke-width="1.5" class="stroke-bright" :transform="`rotate(${elapsed! * 3.6} 9 9)`" />
    </template>
  </svg>
</template>
