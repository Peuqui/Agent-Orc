<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useTemplateRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import type { QuotaWindow } from '../api'
import { useSessions } from '../composables/useSessions'
import { useNow } from '../composables/useNow'
import { formatMoment } from '../format'
import { elapsedPercent, quotaLevel } from '../usage'
import UsageBar from './UsageBar.vue'
import UsageMeter from './UsageMeter.vue'

// The usage limits of the account in one line without a card, for every page: the bars where they
// fit into the room the panel gets (measured, not the window), small rings otherwise (phones too),
// whose reset shows on hover or tap. The rings wrap where one line is too short for them: their
// names stay, two limits could not be told apart without. Nothing until an agent has reported.
const { quotas } = useSessions()
const reported = computed(() => quotas.value.filter((quota) => Object.keys(quota.windows).length > 0))
const { t, te, locale } = useI18n()
const MILLISECONDS_PER_SECOND = 1000
const now = useNow()

// A used up limit says on the ring itself until when (a phone has no hover).
function untilNote(window: QuotaWindow): string | undefined {
  if (Math.round(window.used_percentage) < 100) return undefined
  const when = formatMoment(new Date(window.resets_at * MILLISECONDS_PER_SECOND), locale.value)
  return t('quota.until', { when })
}

function windowLabel(name: string): string {
  return te(`quota.${name}`) ? t(`quota.${name}`) : name
}

function shortLabel(name: string): string {
  return te(`quota.short.${name}`) ? t(`quota.short.${name}`) : name
}

function resetText(window: QuotaWindow): string {
  const when = formatMoment(new Date(window.resets_at * MILLISECONDS_PER_SECOND), locale.value)
  return t('quota.reset', { when })
}

// Measured, not a fixed width: what the bars need depends on the language and on the reset text
// (a time today, a weekday later), and a fixed threshold let them run into the buttons beside the
// panel (30.11.2026). The bars stay laid out while hidden (invisible, out of the flow), so their
// width is known before they show.
const room = useTemplateRef<HTMLElement>('room')
const barRows = useTemplateRef<HTMLElement[]>('barRows')
const barsFit = ref(false)
const resizes = new ResizeObserver(measure)

function measure(): void {
  const panel = room.value
  if (!panel) return
  // The room inside the panel's padding (the page gives it some, sm:px-3).
  const style = getComputedStyle(panel)
  const available = panel.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)
  const rows = barRows.value ?? []
  // A row's card adds its border around the bars.
  barsFit.value = rows.length > 0 && rows.every((row) => {
    const card = row.parentElement!
    return row.scrollWidth + card.offsetWidth - card.clientWidth <= available
  })
}

// The rows' array may be refilled in place (v-for), so its length is what is watched.
watch(() => [room.value, barRows.value?.length], () => {
  resizes.disconnect()
  if (room.value) resizes.observe(room.value)
  for (const row of barRows.value ?? []) resizes.observe(row)
}, { flush: 'post' })
onBeforeUnmount(() => resizes.disconnect())

function detail(window: QuotaWindow): string {
  const when = formatMoment(new Date(window.resets_at * MILLISECONDS_PER_SECOND), locale.value)
  return t('quota.detail', { percent: Math.round(window.used_percentage), when })
}
</script>

<template>
  <!-- One root, so a class from outside applies to the whole panel; it is also the room the bars
       are measured against. It clips: the hidden bars, wider than the room, must not widen a
       scrolling page. -->
  <div ref="room" class="overflow-hidden">
    <div
      v-for="quota in reported"
      :key="quota.profile"
      class="relative mx-auto flex w-fit items-center rounded-md border border-line-strong"
      :title="$t('quota.title', { agent: quota.label })"
    >
      <!-- The bars where they fit; rings stand in elsewhere. The bars never shrink: what is measured
           is their own width, not what is left of it. -->
      <div
        ref="barRows"
        class="flex w-max py-1 divide-x divide-line-strong"
        :class="{ 'invisible absolute': !barsFit }"
        :aria-hidden="!barsFit"
      >
        <UsageBar
          v-for="(usage, name) in quota.windows"
          :key="name"
          class="shrink-0 px-3"
          :label="windowLabel(String(name))"
          :percent="usage.used_percentage"
          :reset="resetText(usage)"
          :elapsed="elapsedPercent(String(name), usage.resets_at, now)"
        />
      </div>
      <div v-if="!barsFit" class="flex flex-wrap justify-center gap-x-2.5 px-1.5">
        <UsageMeter
          v-for="(usage, name) in quota.windows"
          :key="name"
          wraps
          :percent="usage.used_percentage"
          :level="quotaLevel(usage.used_percentage)"
          :elapsed="elapsedPercent(String(name), usage.resets_at, now)"
          :note="untilNote(usage)"
          :title="`${windowLabel(String(name))}: ${detail(usage)}`"
          :detail="`${shortLabel(String(name))} ${Math.round(usage.used_percentage)} %`"
        />
      </div>
    </div>
  </div>
</template>
