<script setup lang="ts">
import { computed } from 'vue'
import type { AutoYesRefusal } from '../api'

// Why this request waits for the user although the agent's automatic yes is on. For a command it shows
// the places that decided it: they are often beyond where the card cuts the command short.
const props = defineProps<{ refusal: AutoYesRefusal }>()
const PLACES_SHOWN = 3
const words = computed(() => [...new Set(props.refusal.places.map((place) => place.word))].join(', '))
const more = computed(() => props.refusal.places.length - PLACES_SHOWN)
</script>

<template>
  <div class="flex flex-col gap-1 text-highlight-200">
    <span>{{ $t(`autoYes.refused.${refusal.kind}`, { words }) }}</span>
    <code
      v-for="(place, index) in refusal.places.slice(0, PLACES_SHOWN)"
      :key="index"
      class="rounded bg-sunken/60 px-2 py-1 font-mono text-xs break-all whitespace-pre-wrap text-soft"
    >{{ place.before }}<mark class="bg-transparent font-bold text-highlight-300 underline">{{ place.word }}</mark>{{ place.after }}</code>
    <span v-if="more > 0" class="text-xs">{{ $t('autoYes.refused.more', { count: more }) }}</span>
  </div>
</template>
