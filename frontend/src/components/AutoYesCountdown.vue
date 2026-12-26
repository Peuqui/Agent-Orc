<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { formatCountdown } from '../format'

// How long until the request gets its automatic yes (`at`, Unix seconds), and the button that stops it.
const props = defineProps<{ at: number }>()
const emit = defineEmits<{ hold: [] }>()
const now = ref(Date.now())
const ticker = window.setInterval(() => (now.value = Date.now()), 1000)
onBeforeUnmount(() => window.clearInterval(ticker))
const left = computed(() => formatCountdown(Math.ceil(props.at - now.value / 1000)))
</script>

<template>
  <div class="flex items-center gap-2 text-highlight-200">
    <span class="tabular-nums">{{ $t('autoYes.countdown', { time: left }) }}</span>
    <button type="button" class="btn-secondary btn-small" @click="emit('hold')">{{ $t('autoYes.hold') }}</button>
  </div>
</template>
