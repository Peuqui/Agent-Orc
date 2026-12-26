<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useNow } from '../composables/useNow'
import { formatDate, formatMinutes } from '../format'

// When an agent asked (Unix seconds) and how long it has been waiting since.
const props = defineProps<{ since: number }>()
const { locale } = useI18n()
const now = useNow()
const asked = computed(() => formatDate(new Date(props.since * 1000), locale.value))
</script>

<template>
  <span class="text-xs text-highlight-300">{{ $t('approval.waitingSince', { asked, time: formatMinutes(now - since) }) }}</span>
</template>
