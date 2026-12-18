<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { type Approval } from '../api'
import { renderMarkdown } from '../markdown'
import { useApi } from '../composables/useHostContext'
import { useToast } from '../composables/useToast'
import BaseDialog from './BaseDialog.vue'

// All of what one request asks for, to decide on it: the card cuts it short. The answers come with the slot.
const props = defineProps<{ sessionId: string; approval: Approval; title: string }>()
const emit = defineEmits<{ close: [] }>()

const api = useApi()
const toast = useToast()
const fields = ref<[string, string][]>([])

onMounted(async () => {
  if (props.approval.plan !== null) return
  try {
    const input = await api.approvalInput(props.sessionId, props.approval.id)
    fields.value = Object.entries(input).map(([name, value]) => [
      name,
      typeof value === 'string' ? value : JSON.stringify(value, null, 2),
    ])
  } catch (error) {
    toast.error(error)
  }
})
</script>

<template>
  <BaseDialog :title="title" tall over @close="emit('close')">
    <div class="min-h-0 flex-1 overflow-y-auto select-text">
      <div v-if="approval.plan !== null" class="markdown note" v-html="renderMarkdown(approval.plan, null)" />
      <template v-for="[name, value] in fields" :key="name">
        <div class="mt-2 text-xs text-soft">{{ name }}</div>
        <pre class="rounded bg-sunken/60 px-2 py-1 font-mono text-xs break-all whitespace-pre-wrap text-main">{{ value }}</pre>
      </template>
    </div>
    <div class="flex shrink-0 flex-col gap-2 pt-3 text-sm"><slot /></div>
  </BaseDialog>
</template>
