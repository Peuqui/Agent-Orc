<script setup lang="ts">
import { computed } from 'vue'
import type { UsageLevel } from '../usage'
import ContextRing from './ContextRing.vue'

// A usage (context window, account limit) as a small ring with its percentage; where there is
// room, a longer text replaces the bare percentage. The text stays grey: only the ring carries
// the warning colour (coloured text looked larger than the grey rows).
const props = defineProps<{
  /** 0 to 100. */
  percent: number
  /** Decides the ring's colour (usage.ts). */
  level: UsageLevel
  /** Shown on hover or tap. */
  title: string
  detail?: string
  /** 0 to 100: the ring shows this time over instead of the usage. */
  elapsed?: number
  /** Always shown after the percentage, however little room there is. */
  note?: string
  /** The detail at every width; short of room the note goes to a line of its own. */
  wraps?: boolean
}>()

const detailShown = computed(() => props.wraps ? '' : 'hidden sm:inline')
</script>

<template>
  <span
    class="inline-flex items-center gap-x-1.5 text-xs whitespace-nowrap text-dim"
    :class="wraps ? 'flex-wrap' : 'shrink-0'"
    :title="title"
  >
    <ContextRing :percent="elapsed ?? percent" :level="elapsed === undefined ? level : 'normal'" />
    <span v-if="detail" :class="detailShown">{{ detail }}</span>
    <span v-if="!detail || !wraps" :class="{ 'sm:hidden': detail }">{{ Math.round(percent) }} %</span>
    <span v-if="note">· {{ note }}</span>
  </span>
</template>
