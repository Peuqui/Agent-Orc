<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api, type DictationService } from '../../api'
import { hasBrowserRecognition, type Microphone, microphones } from '../../composables/useDictation'
import { useServiceMachineName } from '../../composables/useHostContext'
import { useSettings } from '../../composables/useSettings'
import { useToast } from '../../composables/useToast'
import SelectMenu from '../SelectMenu.vue'
import ToggleSwitch from '../ToggleSwitch.vue'

// The dictation. What recognises it (the STT-Suite or the browser) is chosen for this device; where the STT-Suite
// transcribes (CPU or GPU) and whether a dictation goes to the agent at once are the same on every device; what
// the STT-Suite uses is its own business and only shown.
const { dictationEngine, dictationDevice, dictationSendsAtOnce, dictationSounds, dictationMicrophone } = useSettings()
const toast = useToast()
const { t, tm, rt } = useI18n()
const serviceMachine = useServiceMachineName()
// Whether an STT-Suite service is configured, and what it transcribes with; asked when the window opens.
const stt = ref(false)
const service = ref<DictationService | null>(null)
const usesService = computed(() => stt.value && dictationEngine.value === 'stt-suite')
// This device's microphones, asked when the window opens; nameless until the page may use the microphone.
const found = ref<Microphone[]>([])
// Chrome's own entries for the system's choice ("Standard"): the same as the first option here.
const SYSTEM_CHOICE_IDS = new Set(['default', 'communications'])
// Chrome on Android lists the phone's own microphone a second time as "Headset earpiece": the same microphone, with the
// sound sent to the earpiece while it records, as in a call held to the ear. Nothing plays while a dictation records,
// so it only confused.
const SAME_AS_BUILT_IN = new Set(['Headset earpiece'])
const named = computed(() =>
  found.value.filter(
    (microphone) => microphone.label !== '' && !SYSTEM_CHOICE_IDS.has(microphone.id) && !SAME_AS_BUILT_IN.has(microphone.label),
  ),
)
// Chrome on Android names its microphones in English, by what they are ("Speakerphone": the phone's own); the known
// names are said plainly in the locale files, any other stays as the browser gives it.
function microphoneName(label: string): string {
  const plain = (tm('settings.dictationMicrophoneNames') as Record<string, Parameters<typeof rt>[0]>)[label]
  return plain === undefined ? label : rt(plain)
}
const microphoneOptions = computed(() => [
  { value: '', label: t('settings.dictationMicrophoneDefault') },
  ...named.value.map((microphone) => ({ value: microphone.id, label: microphoneName(microphone.label) })),
])
onMounted(async () => {
  try {
    found.value = await microphones()
    const settings = await api.dictationSettings()
    stt.value = settings.stt
    service.value = settings.service
  } catch (error) {
    toast.error(error)
  }
})
</script>

<template>
  <div>
    <!-- Offered with a service only: without one the browser listens anyway. Where the browser has no
         recognition of its own, "Browser" cannot be chosen. -->
    <div v-if="stt" class="text-sm text-soft">
      <div class="flex items-center justify-between gap-2">
        <span>{{ $t('settings.dictationEngine') }}</span>
        <div class="flex overflow-hidden rounded-md border border-line-strong text-xs">
          <button
            v-for="choice in (['stt-suite', 'browser'] as const)"
            :key="choice"
            class="px-2 py-1 disabled:opacity-40"
            :class="dictationEngine === choice ? 'segment-on' : 'text-dim'"
            :disabled="choice === 'browser' && !hasBrowserRecognition"
            @click="dictationEngine = choice"
          >
            {{ $t(`settings.dictationEngine_${choice}`) }}
          </button>
        </div>
      </div>
      <p class="mt-1 text-xs text-hint">{{ $t('settings.dictationEngineHint', { machine: serviceMachine }) }}</p>
      <p v-if="!hasBrowserRecognition" class="mt-1 text-xs text-hint">{{ $t('settings.dictationEngineMissing') }}</p>
    </div>
    <div v-if="usesService && service" class="mt-4 text-sm text-soft">
      <span>{{ $t('settings.dictationService') }}</span>
      <p class="mt-1 text-xs text-dim capitalize">
        {{ $t('settings.dictationServiceLine', service) }}
      </p>
      <p class="mt-1 text-xs text-hint">{{ $t('settings.dictationServiceHint') }}</p>
    </div>
    <!-- The dictation: where the STT-Suite transcribes (CPU or GPU) and whether it goes to the agent at once. -->
    <div class="mt-4 border-t border-line pt-3 text-sm text-soft">
      <div v-if="usesService && service" class="flex items-center justify-between gap-2">
        <span>{{ $t('settings.dictationDevice') }}</span>
        <div class="flex overflow-hidden rounded-md border border-line-strong text-xs">
          <button
            v-for="choice in (['cpu', 'cuda', 'auto'] as const)"
            :key="choice"
            class="px-2 py-1"
            :class="dictationDevice === choice ? 'segment-on' : 'text-dim'"
            @click="dictationDevice = choice"
          >
            {{ $t(`settings.dictationDevice_${choice}`) }}
          </button>
        </div>
      </div>
      <p v-if="usesService && service" class="mt-1 text-xs text-hint">{{ $t('settings.dictationDeviceHint') }}</p>
      <ToggleSwitch class="mt-2 h-7 text-soft" :checked="dictationSendsAtOnce" @click="dictationSendsAtOnce = !dictationSendsAtOnce">
        {{ $t('settings.dictationSendsAtOnce') }}
      </ToggleSwitch>
      <p class="mt-1 text-xs text-hint">{{ $t('settings.dictationSendsAtOnceHint') }}</p>
    </div>
    <!-- Only the recording for the STT-Suite can choose; the browser's recognition listens with the system's. -->
    <div v-if="usesService" class="mt-4 border-t border-line pt-3 text-sm text-soft">
      <label class="flex flex-col gap-1">
        {{ $t('settings.dictationMicrophone') }}
        <SelectMenu v-model="dictationMicrophone" :options="microphoneOptions" button-class="input text-sm text-main" />
      </label>
      <p class="mt-1 text-xs text-hint">{{ $t('settings.dictationMicrophoneHint') }}</p>
      <p v-if="named.length === 0" class="mt-1 text-xs text-hint">{{ $t('settings.dictationMicrophoneNoNames') }}</p>
    </div>
    <div class="mt-4 border-t border-line pt-3 text-sm text-soft">
      <div class="flex items-center justify-between gap-2">
        <span>{{ $t('settings.dictationSounds') }}</span>
        <div class="flex overflow-hidden rounded-md border border-line-strong text-xs">
          <button
            v-for="choice in (['sine', 'puck'] as const)"
            :key="choice"
            class="px-2 py-1"
            :class="dictationSounds === choice ? 'segment-on' : 'text-dim'"
            @click="dictationSounds = choice"
          >
            {{ $t(`settings.dictationSounds_${choice}`) }}
          </button>
        </div>
      </div>
      <p class="mt-1 text-xs text-hint">{{ $t('settings.dictationSoundsHint') }}</p>
    </div>

  </div>
</template>
