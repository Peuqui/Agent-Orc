<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { type Approval, type ApprovalAnswer } from '../api'
import { type PermissionSuggestion, suggestionText } from '../permissionSuggestions'
import { APPROVAL_FIRST_ATTRIBUTE } from '../columns'
import AppIcon from './AppIcon.vue'
import AutoYesCountdown from './AutoYesCountdown.vue'
import AutoYesRefused from './AutoYesRefused.vue'
import { useMachineName } from '../composables/useHostContext'

// The answers to one permission request: on its card and in the dialog showing all of it. named: with a
// button that goes to the agent (`open`), for places away from it. hold: its automatic yes is stopped.
const props = defineProps<{ approval: Approval; named?: boolean }>()
const emit = defineEmits<{ answer: [ApprovalAnswer]; open: []; hold: [] }>()

// The machine the agent runs on (the surroundings name it), which its local settings belong to.
const machine = useMachineName()
const { t } = useI18n()

/** Claude Code's offers to stop asking that the web app shows, with their index in the request. */
const offers = computed(() =>
  props.approval.suggestions.flatMap((suggestion: PermissionSuggestion, index) => {
    const text = suggestionText(suggestion)
    if (text === null) return []
    const what =
      text.kind === 'rules'
        ? text.text
        : text.kind === 'mode'
          ? t('approval.alwaysMode', { mode: t(`permission.modes.${text.mode}`) })
          : t('approval.alwaysDirectories', { what: text.text })
    const where = t(`approval.where.${suggestion.destination}`, { machine: machine.value })
    return [{ index, label: t('approval.always', { what }), title: t('approval.alwaysTitle', { where }) }]
  }),
)

// What Claude should do instead, sent with a denial, as the terminal's "No, and tell Claude what to do
// differently". A denial without it stops Claude, as Esc does.
const instead = defineModel<string>({ default: '' })

function deny(): void {
  const message = instead.value.trim()
  emit('answer', message ? { allow: false, message } : { allow: false })
}

const denyLabel = computed(() => {
  if (!instead.value.trim()) return t('approval.stop')
  return props.approval.plan === null ? t('approval.sendInstead') : t('approval.keepPlanning')
})
</script>

<template>
  <AutoYesCountdown v-if="approval.auto_yes_at !== null" :at="approval.auto_yes_at" @hold="emit('hold')" />
  <AutoYesRefused v-else-if="approval.auto_yes_refusal" :refusal="approval.auto_yes_refusal" />
  <div class="flex flex-wrap gap-2">
    <!-- A plan goes ahead in one of the modes the agent may run in, as the terminal offers them. -->
    <template v-if="approval.plan !== null">
      <button
        v-for="(mode, index) in approval.modes"
        :key="mode"
        type="button"
        class="btn-primary btn-small"
        v-bind="index === 0 ? { [APPROVAL_FIRST_ATTRIBUTE]: '' } : {}"
        @click="emit('answer', { allow: true, mode })"
      >
        {{ $t('approval.approvePlan', { mode: $t(`permission.modes.${mode}`) }) }}
      </button>
    </template>
    <template v-else>
      <button class="btn-primary btn-small" v-bind="{ [APPROVAL_FIRST_ATTRIBUTE]: '' }" @click="emit('answer', { allow: true })">
        {{ $t('approval.allow') }}
      </button>
      <!-- As the terminal's "Yes, and don't ask again for ...": the rule Claude Code proposed, applied as it would. -->
      <button
        v-for="offer in offers"
        :key="offer.index"
        type="button"
        class="btn-secondary btn-small max-w-full text-left break-all"
        :title="offer.title"
        @click="emit('answer', { allow: true, suggestion: offer.index })"
      >
        {{ offer.label }}
      </button>
    </template>
    <button
      v-if="named"
      type="button"
      class="btn-secondary btn-small ml-auto"
      :title="$t('approval.openAgent')"
      @click="emit('open')"
    >
      <AppIcon name="agents" />{{ $t('approval.goTo') }}
    </button>
  </div>
  <form class="flex gap-2" @submit.prevent="deny">
    <input
      v-model="instead"
      class="input min-w-0 flex-1 py-1 text-sm"
      :placeholder="approval.plan === null ? $t('approval.insteadHint') : $t('approval.changeHint')"
      enterkeyhint="send"
      @input="approval.auto_yes_at !== null && emit('hold')"
    />
    <button type="submit" class="btn-secondary btn-small" :title="instead.trim() ? undefined : $t('approval.stopTitle')">
      {{ denyLabel }}
    </button>
  </form>
</template>
