<script setup lang="ts">
import { type AgentSession, type DialogKey } from '../api'
import AppIcon from './AppIcon.vue'
import WaitingSince from './WaitingSince.vue'
import { sessionName, useSessions } from '../composables/useSessions'
import { useApi } from '../composables/useHostContext'
import { useToast } from '../composables/useToast'

// A dialog waiting in the agent's terminal (a menu, a question, an offer of Claude Code), as it
// stands there, with the keys that answer it. named, hostName, open, fold: as for a permission request.
const props = defineProps<{ session: AgentSession; named?: boolean; hostName?: string | null }>()
const emit = defineEmits<{ open: []; fold: [] }>()

const { refresh } = useSessions()
const api = useApi()
const toast = useToast()

const KEYS: { key: DialogKey; label: string }[] = [
  { key: 'up', label: '↑' },
  { key: 'down', label: '↓' },
  { key: 'enter', label: '⏎' },
  { key: 'escape', label: 'Esc' },
]

async function press(key: DialogKey): Promise<void> {
  try {
    await api.pressDialogKey(props.session.id, key)
  } catch (error) {
    toast.error(error)
  }
  await refresh()
}
</script>

<template>
  <div
    v-if="session.dialog"
    class="controls-zoom flex flex-col gap-2 rounded-lg border border-highlight-500 bg-highlight-950/40 px-3 py-2 text-sm"
  >
    <div v-if="named" class="flex items-start gap-2">
      <span class="flex-1 font-semibold text-highlight-200">
        {{ sessionName(session) }}<span v-if="hostName" class="font-normal"> · {{ hostName }}</span>
      </span>
      <button type="button" class="btn-icon -mt-1 -mr-2 size-8 shrink-0" :aria-label="$t('common.close')" :title="$t('common.close')" @click="emit('fold')">×</button>
    </div>
    <span class="text-highlight-200">{{ $t('dialog.title') }}</span>
    <WaitingSince :since="session.dialog.since" />
    <pre class="max-h-64 overflow-auto rounded bg-sunken/60 px-2 py-1 font-mono text-xs whitespace-pre-wrap text-main select-text">{{ session.dialog.text }}</pre>
    <div class="flex flex-wrap gap-2">
      <button
        v-for="{ key, label } in KEYS"
        :key="key"
        type="button"
        class="btn-secondary btn-small min-w-12"
        :aria-label="$t(`dialog.${key}`)"
        :title="$t(`dialog.${key}`)"
        @click="press(key)"
      >
        {{ label }}
      </button>
      <button v-if="named" type="button" class="btn-secondary btn-small ml-auto" :title="$t('approval.openAgent')" @click="emit('open')">
        <AppIcon name="agents" />{{ $t('approval.goTo') }}
      </button>
    </div>
    <p class="text-xs text-highlight-300/70">{{ $t('dialog.hint') }}</p>
  </div>
</template>
