<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { AgentSession } from '../api'
import { useApi } from '../composables/useHostContext'
import { sessionName, useSessions } from '../composables/useSessions'
import { useToast } from '../composables/useToast'
import AgentSwitch from './AgentSwitch.vue'

// Answering this agent's permission requests with yes by itself; compact it is only a check mark
// with an "A". Switching it on says in words what still waits for the user: a phone has no tooltip.
const props = defineProps<{ session: AgentSession; compact?: boolean }>()
const { t } = useI18n()
const api = useApi()
const toast = useToast()
const { refresh } = useSessions()
const autoYes = computed(() => props.session.auto_yes)
const exceptions = computed(() => ({ commands: autoYes.value.always_ask.join(', ') }))

async function toggle(): Promise<void> {
  const next = !autoYes.value.enabled
  try {
    await api.setAutoYes(props.session.id, next)
  } catch (error) {
    toast.error(error)
    return
  }
  const name = sessionName(props.session)
  toast.info(next ? t('autoYes.switchedOn', { name, ...exceptions.value }) : t('autoYes.switchedOff', { name }))
  await refresh()
}
</script>

<template>
  <AgentSwitch
    v-if="autoYes.available"
    icon="check"
    auto
    :enabled="autoYes.enabled"
    :compact="compact"
    :label="$t('autoYes.label')"
    :title="$t(autoYes.enabled ? 'autoYes.onHint' : 'autoYes.offHint', exceptions)"
    @toggle="toggle"
  />
</template>
