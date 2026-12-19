<script setup lang="ts">
import { computed } from 'vue'
import { quotaLevel, usageTone } from '../usage'

// What belongs together stands together: the bar, right next to it the percentage, then (set off
// by a wider gap) when the limit resets.
const props = defineProps<{ label: string; percent: number; reset: string; elapsed?: number }>()

const tone = computed(() => usageTone(quotaLevel(props.percent)))
</script>

<template>
  <div class="flex items-center gap-2 text-xs text-dim">
    <!-- Fixed widths, so bars stacked in one card line up. -->
    <span class="w-16 shrink-0 whitespace-nowrap">{{ label }}</span>
    <!-- As in ContextRing: the time over in green below the usage in red. -->
    <div class="relative h-1.5 w-20 shrink-0 overflow-hidden rounded-full bg-raised">
      <div v-if="elapsed !== undefined" class="absolute inset-y-0 left-0 bg-ok-400" :style="{ width: `${elapsed}%` }" />
      <div
        class="absolute inset-y-0 left-0 rounded-full"
        :class="elapsed === undefined ? tone.bar : 'bg-accent-500'"
        :style="{ width: `${Math.min(100, percent)}%` }"
      />
    </div>
    <span class="flex shrink-0 gap-4 whitespace-nowrap" :class="tone.text">
      <span class="tabular-nums">{{ Math.round(percent) }} %</span>
      <span>{{ reset }}</span>
    </span>
  </div>
</template>
