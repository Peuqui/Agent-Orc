<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTokenFormat } from '../composables/useTokenFormat'
import { contextLevel } from '../usage'
import UsageMeter from './UsageMeter.vue'

// The agent's context fill, as Claude reports it (against the window it works with): the tokens
// too where there is room, unless compact. Red once its handover is due.
const props = defineProps<{ tokens: number; percent: number; handoverDue: boolean; compact?: boolean }>()
const { t } = useI18n()
const formatTokens = useTokenFormat()

const text = computed(() =>
  t('sessions.context', {
    used: formatTokens(props.tokens),
    percent: props.percent,
  }),
)
</script>

<template>
  <UsageMeter :percent="percent" :level="contextLevel(percent, handoverDue)" :title="text" :detail="compact ? undefined : text" />
</template>
