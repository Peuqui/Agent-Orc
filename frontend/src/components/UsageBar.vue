<script setup lang="ts">
import { computed } from 'vue'
import { paceSplit, quotaLevel, usageTone } from '../usage'

// What belongs together stands together: the bar, right next to it the percentage, then (set off
// by a wider gap) when the limit resets.
const props = defineProps<{ label: string; percent: number; reset: string; elapsed?: number }>()

const tone = computed(() => usageTone(quotaLevel(props.percent)))
// As in ContextRing: green as far as time has passed, red beyond.
const split = computed(() => (props.elapsed === undefined ? null : paceSplit(props.percent, props.elapsed)))
</script>

<template>
  <div class="flex items-center gap-2 text-xs text-dim">
    <!-- Fixed widths, so bars stacked in one card line up. -->
    <span class="w-16 shrink-0 whitespace-nowrap">{{ label }}</span>
    <div class="relative h-2.5 w-20 shrink-0">
      <div class="absolute inset-x-0 top-0.5 flex h-1.5 overflow-hidden rounded-full bg-raised">
        <template v-if="split">
          <div class="h-full bg-ok-400" :style="{ width: `${split.within}%` }" />
          <div class="h-full bg-accent-500" :style="{ width: `${split.ahead}%` }" />
        </template>
        <div v-else class="h-full rounded-full" :class="tone.bar" :style="{ width: `${Math.min(100, percent)}%` }" />
      </div>
      <div v-if="elapsed !== undefined" class="absolute inset-y-0 w-0.5 -translate-x-1/2 bg-bright" :style="{ left: `${elapsed}%` }" />
    </div>
    <span class="flex shrink-0 gap-4 whitespace-nowrap" :class="tone.text">
      <span class="tabular-nums">{{ Math.round(percent) }} %</span>
      <span>{{ reset }}</span>
    </span>
  </div>
</template>
