<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, NETWORK_ERROR, api, appVersion, authenticated, currentHost } from './api'
import AppHeader from './components/AppHeader.vue'
import ApprovalBanner from './components/ApprovalBanner.vue'
import BottomNav from './components/BottomNav.vue'
import DictationPointer from './components/DictationPointer.vue'
import AppIcon from './components/AppIcon.vue'
import SettingsSync from './components/SettingsSync.vue'
import ToastList from './components/ToastList.vue'
import UpdateBanner from './components/UpdateBanner.vue'
import { COLUMN_TAB, TOUCH_DEVICE } from './device'
import { viewportContent } from './viewport'
import { useCodeCopy } from './composables/useCodeCopy'
import { sharedSettings } from './composables/useSharedSettings'
import { usePush } from './composables/usePush'
import { useSettings } from './composables/useSettings'
import { useSessions } from './composables/useSessions'
import { useToast } from './composables/useToast'
import LoginView from './views/LoginView.vue'

const { startPolling, stopPolling, loadProfiles } = useSessions()
const toast = useToast()
const { restore: restorePush } = usePush()
// The controls' size reaches the stylesheet as a variable (`.controls-zoom`); each document of a
// workspace (its columns are iframes) sets its own from the shared setting.
const { controlsScale, displayScale } = useSettings()
watch(controlsScale, (percent) => document.documentElement.style.setProperty('--controls-zoom', String(percent / 100)), {
  immediate: true,
})
useCodeCopy()
const route = useRoute()
const router = useRouter()
// A column of the workspace shows its agent's terminal in an iframe; pages opened from there
// (the project folder) get no app header or navigation, which would lead to a workspace inside
// the column, but a way back to the column's terminal.
const columnTab = COLUMN_TAB

function backToTerminal(): void {
  if (columnTab) void router.push({ path: `/terminal/${encodeURIComponent(columnTab)}`, query: { embedded: null } })
}

const unreachable = ref(false)

async function checkLogin(): Promise<void> {
  unreachable.value = false
  try {
    appVersion.value = (await api.me()).version
    authenticated.value = true
  } catch (error) {
    if (error instanceof ApiError && error.code === NETWORK_ERROR) unreachable.value = true
    // A 401 already switched to the login view; anything else is a real problem.
    else if (!(error instanceof ApiError && error.status === 401)) toast.error(error)
  }
}

onMounted(checkLogin)

// The full-screen views (workspace, terminal, ...) fill the screen and scroll inside; the page
// itself must not scroll. A page that did (the browser pans it to a focused field, and the
// offset stayed after the keyboard closed) lost its header at the top.
watch(
  () => Boolean(route.meta.fullscreen),
  (fullscreen) => document.documentElement.classList.toggle('app-shell', fullscreen),
  { immediate: true },
)

// The page at the top of the tab, not a workspace column's.
const TOP_PAGE = window.self === window.top

watch(authenticated, (isAuthenticated) => {
  if (isAuthenticated) {
    startPolling()
    loadProfiles().catch(toast.error)
    // The devices subscribe at the Zentrale, once for all its pages.
    if (TOP_PAGE && currentHost === null) restorePush().catch(toast.error)
  } else {
    stopPolling()
  }
})

// The display size belongs to the page at the top: the columns' iframes are laid out inside it. Again after a
// rotation, which changes the screen's width.
if (TOP_PAGE && TOUCH_DEVICE) {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')!
  const original = meta.content
  const applyDisplayScale = (): void => {
    const content = viewportContent(original, displayScale.value, window.screen.width)
    if (meta.content !== content) meta.content = content
  }
  watch(displayScale, applyDisplayScale, { immediate: true })
  window.addEventListener('resize', applyDisplayScale)
}
</script>

<template>
  <div v-if="unreachable" class="flex min-h-dvh flex-col items-center justify-center gap-4 px-4">
    <p class="text-soft">{{ $t('errors.NetworkError') }}</p>
    <button class="btn-primary" @click="checkLogin">{{ $t('app.retry') }}</button>
  </div>
  <LoginView v-else-if="authenticated === false" />
  <!-- Nothing is shown before the shared settings (the server's) have arrived: the views read them. -->
  <div v-else-if="authenticated && sharedSettings === null" class="min-h-dvh" />
  <!-- A page per address path; the editor also per file (its query), so a link from one file to
       another loads the other instead of keeping the first. -->
  <RouterView v-else-if="authenticated && route.meta.fullscreen" v-slot="{ Component }">
    <component :is="Component" :key="route.meta.perQuery ? route.fullPath : route.path" />
  </RouterView>
  <div v-else-if="authenticated && columnTab" class="min-h-dvh">
    <header class="flex items-center gap-1 border-b border-line-subtle px-1 py-1">
      <button class="btn-icon" :aria-label="$t('app.backToTerminal')" @click="backToTerminal">
        <AppIcon name="up" class="-rotate-90" />
      </button>
      <span class="text-sm text-soft">{{ $t('app.backToTerminal') }}</span>
    </header>
    <main class="px-3 py-3">
      <RouterView />
    </main>
  </div>
  <div v-else-if="authenticated" class="min-h-dvh pb-[calc(var(--bottom-nav-height)+1rem)]">
    <AppHeader />
    <main class="page-width py-4">
      <RouterView />
    </main>
    <BottomNav />
  </div>
  <SettingsSync v-if="authenticated" />
  <ApprovalBanner v-if="authenticated" />
  <!-- The badge of a running dictation, anywhere in the tab: the page at the top draws it (dictationPointer.ts). -->
  <DictationPointer v-if="TOP_PAGE" />
  <ToastList />
  <UpdateBanner />
</template>
