<script setup lang="ts">
import { computed } from 'vue'
import { quotaLevel, usageTone } from '../usage'

// What belongs together stands together: the bar, right next to it the percentage, then (set off
// by a wider gap) when the limit resets.
// `elapsed` (0 to 100): the bar shows this time over instead of the usage.
const props = defineProps<{ label: string; percent: number; reset: string; elapsed?: number }>()

const tone = computed(() => usageTone(quotaLevel(props.percent)))
</script>

<template>
  <div class="flex items-center gap-2 text-xs text-dim">
    <!-- Fixed widths, so bars stacked in one card line up. -->
    <span class="w-16 shrink-0 whitespace-nowrap">{{ label }}</span>
    <div class="h-1.5 w-20 shrink-0 overflow-hidden rounded-full bg-raised">
      <div class="h-full rounded-full" :class="elapsed === undefined ? tone.bar : 'bg-ok-400'" :style="{ width: `${Math.min(100, elapsed ?? percent)}%` }" />
    </div>
    <span class="flex shrink-0 gap-4 whitespace-nowrap" :class="tone.text">
      <span class="tabular-nums">{{ Math.round(percent) }} %</span>
      <span>{{ reset }}</span>
    </span>
  </div>
</template>
