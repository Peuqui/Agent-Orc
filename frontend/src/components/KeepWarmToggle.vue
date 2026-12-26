<script setup lang="ts">
import { computed } from 'vue'
import type { AgentSession } from '../api'
import { useApi } from '../composables/useHostContext'
import { useToast } from '../composables/useToast'
import AgentSwitch from './AgentSwitch.vue'

// Keeping this agent's prompt cache (or local model) warm; compact it is only a flame.
const props = defineProps<{ session: AgentSession; compact?: boolean }>()
const api = useApi()
const toast = useToast()
const keepWarm = computed(() => props.session.keep_warm)

async function toggle(): Promise<void> {
  const next = !keepWarm.value.enabled
  try {
    await api.setKeepWarm(props.session.id, next)
  } catch (error) {
    toast.error(error)
  }
}
</script>

<template>
  <AgentSwitch
    v-if="keepWarm.available"
    icon="flame"
    :enabled="keepWarm.enabled"
    :compact="compact"
    :label="$t('keepWarm.label')"
    :title="$t(keepWarm.enabled ? 'keepWarm.onHint' : 'keepWarm.offHint', { count: keepWarm.pings, max: keepWarm.max_pings })"
    @toggle="toggle"
  />
</template>
