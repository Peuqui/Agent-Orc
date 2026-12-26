<script setup lang="ts">
import type { IconName } from '../icons'
import AppIcon from './AppIcon.vue'

// A switch of one agent next to its name: on (amber) or off. Compact (a terminal's narrow header,
// where the agent's name needs the room) it is only its icon; `auto` puts the "A" on it that marks
// what happens by itself, as on the speaker that reads by itself.
defineProps<{ enabled: boolean; label: string; title: string; icon: IconName; auto?: boolean; compact?: boolean }>()
const emit = defineEmits<{ toggle: [] }>()
</script>

<template>
  <button
    type="button"
    class="relative shrink-0 rounded-full border text-xs whitespace-nowrap"
    :class="[
      compact ? 'p-1' : 'px-2',
      enabled ? 'border-highlight-300 text-highlight-300' : 'border-line-strong text-muted',
    ]"
    :aria-pressed="enabled"
    :aria-label="label"
    :title="title"
    @click.stop="emit('toggle')"
    @pointerdown.stop
  >
    <template v-if="compact">
      <AppIcon :name="icon" class="size-4" />
      <span
        v-if="auto"
        class="absolute -right-1 -bottom-1 rounded px-[3px] text-[9px] leading-tight font-bold"
        :class="enabled ? 'bg-highlight-500 text-on-highlight' : 'bg-raised-strong text-main'"
        aria-hidden="true"
      >A</span>
    </template>
    <template v-else>{{ label }}</template>
  </button>
</template>
