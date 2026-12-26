<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { type AgentSession, type Approval, type ApprovalAnswer } from '../api'
import { renderMarkdown } from '../markdown'
import { APPROVAL_ATTRIBUTE } from '../columns'
import ApprovalActions from './ApprovalActions.vue'
import ApprovalDetail from './ApprovalDetail.vue'
import DialogNotice from './DialogNotice.vue'
import WaitingSince from './WaitingSince.vue'
import { sessionName, useSessions } from '../composables/useSessions'
import { useApi } from '../composables/useHostContext'
import { useToast } from '../composables/useToast'
import { useHiddenAtOnce } from '../composables/useHiddenAtOnce'

// named: shows whose request it is, with a button that goes to that agent (`open`) to see what it
// is about before deciding, for places away from it, and × to fold it to a pill (`fold`, the
// banner's). hostName: another machine's agent, which says whose it is.
// inTerminal: at the terminal itself, where a dialog is seen as it is.
const props = defineProps<{ session: AgentSession; named?: boolean; hostName?: string | null; inTerminal?: boolean }>()
// leave: Escape on the request, to go back to typing without deciding.
const emit = defineEmits<{ open: []; leave: []; fold: [] }>()

const { refresh } = useSessions()
const api = useApi()
const toast = useToast()

// What Claude should do instead, typed per request.
const instead = reactive<Record<string, string>>({})

const { shown, deal } = useHiddenAtOnce(() => props.session.approvals)

// The request shown in full; gone with the request.
const detailId = ref<string | null>(null)
const detail = computed(() => shown.value.find((approval) => approval.id === detailId.value))

async function answer(approval: Approval, decision: ApprovalAnswer): Promise<void> {
  await deal(approval.id, () => api.answerApproval(props.session.id, approval.id, decision))
  await refresh()
}

// Its automatic yes is stopped: by the button, or by starting to type what Claude should do instead.
async function hold(approval: Approval): Promise<void> {
  try {
    await api.holdApproval(props.session.id, approval.id)
  } catch (error) {
    toast.error(error)
  }
  await refresh()
}
</script>

<template>
  <!-- The agent asks for a permission; the terminal asks too, the first answer counts. -->
  <div v-if="shown.length || (session.dialog && !inTerminal)" class="flex flex-col gap-2">
    <DialogNotice
      v-if="!inTerminal"
      :session="session"
      :named="named"
      :host-name="hostName"
      @open="emit('open')"
      @fold="emit('fold')"
    />
    <div
      v-for="approval in shown"
      :key="approval.id"
      class="controls-zoom flex flex-col gap-2 rounded-lg border border-highlight-500 bg-highlight-950/40 px-3 py-2 text-sm"
      v-bind="{ [APPROVAL_ATTRIBUTE]: '' }"
      @keydown.esc="emit('leave')"
    >
      <div v-if="named" class="flex items-start gap-2">
        <span class="flex-1 font-semibold text-highlight-200">
          {{ sessionName(session) }}<span v-if="hostName" class="font-normal"> · {{ hostName }}</span>
        </span>
        <button
          type="button"
          class="btn-icon -mt-1 -mr-2 size-8 shrink-0"
          :aria-label="$t('common.close')"
          :title="$t('common.close')"
          @click="emit('fold')"
        >
          ×
        </button>
      </div>
      <span class="text-highlight-200">
        <template v-if="approval.plan !== null">{{ $t('approval.plan') }}</template>
        <template v-else>
          {{ $t(approval.agent === null ? 'approval.asks' : 'approval.asksSubagent', { tool: approval.tool }) }}
          <span v-if="approval.description" class="text-highlight-300/70"> · {{ approval.description }}</span>
        </template>
      </span>
      <WaitingSince :since="approval.asked_at" />
      <!-- A tap shows all of it: here it is cut short. -->
      <button type="button" class="flex flex-col gap-1 rounded bg-sunken/60 px-2 py-1 text-left" @click="detailId = approval.id">
        <span v-if="approval.plan !== null" class="markdown note max-h-72 overflow-hidden" v-html="renderMarkdown(approval.plan, null)" />
        <code v-else class="line-clamp-3 font-mono text-xs break-all text-main">{{ approval.subject }}</code>
        <span class="self-end text-xs text-highlight-300 underline">{{ $t('approval.showAll') }}</span>
      </button>
      <ApprovalActions
        v-model="instead[approval.id]"
        :approval="approval"
        :named="named"
        @answer="(decision) => answer(approval, decision)"
        @open="emit('open')"
        @hold="hold(approval)"
      />
    </div>
    <!-- At the input (not away from the agent): what the message field below does meanwhile. -->
    <p v-if="!named && session.awaiting_answers" class="controls-zoom px-3 pb-2 text-xs text-highlight-200">
      {{ $t(session.awaiting_answers === 1 ? 'approval.fieldAnswers' : 'approval.fieldLocked') }}
    </p>
    <ApprovalDetail
      v-if="detail"
      :key="detail.id"
      :session-id="session.id"
      :approval="detail"
      :title="`${sessionName(session)} · ${detail.tool}`"
      @close="detailId = null"
    >
      <ApprovalActions v-model="instead[detail.id]" :approval="detail" @answer="(decision) => answer(detail!, decision)" @hold="hold(detail!)" />
    </ApprovalDetail>
  </div>
</template>
