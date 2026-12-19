<script setup lang="ts">
import { attachControlPopup, controlPopupProps, vSelectInput } from '../lib/utils'
import { AutoComplete as TAutoComplete, Option as TOption, Radio as TRadio } from 'tdesign-vue-next'
import TSelect from '../components/design-system/AppSelect.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../components/ui/sheet'
import AppIconButton from '@/components/design-system/AppIconButton.vue'
import { BookOpenCheck, Boxes, Check, ChevronDown, CircleCheck, Cpu, FilePenLine, Info, Layers, Pencil, Plus, Server, Trash2, Undo2 } from '@lucide/vue'
import { onBeforeRouteLeave } from 'vue-router'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import AppButton from '@/components/design-system/AppButton.vue'
import AppHelpTooltip from '@/components/design-system/AppHelpTooltip.vue'
import StatePanel from '@/components/design-system/StatePanel.vue'

import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'

import {
  copyModelTaskBindings,
  MODEL_PROFILE_LIMITS,
  PROTOCOL_LABELS,
  REASONING_EFFORT_LABELS,
  modelProfilesApi,
  type ModelExecutionStatus,
  type ModelProfile,
  type ModelProtocol,
  type ModelProfileUpsertInput,
  type ModelTaskBindings,
  type ModelTaskKey,
  type ProviderPreset,
  type ReasoningEffort,
  type RequestSpeedMode,
} from '../api/model-profiles'
import { useConfirm } from '../composables/useConfirm'
import { useModelProfilesStore } from '../stores/model-profiles'
import '../styles/model-profiles.css'

const drawerOpen = ref(false)
const accountStatuses = ref<Record<string, ModelExecutionStatus>>({})
const accountController = new AbortController()

interface ModelProfileDraft {
  sourceName: string | null
  providerId: string
  protocol: ModelProtocol
  relay: boolean
  name: string
  baseUrl: string
  apiKey: string
  hasApiKey: boolean
  defaultModel: string
  configBaseUrl: string
  configApiKey: string
  hasConfigApiKey: boolean
  classTeacherModel: string
  requestSpeedMode: RequestSpeedMode
  maxConcurrentRequests: number
  requestsPerMinute: number
  maxAutoRetries: number | null
  requestTimeoutSeconds: number | null
}

const profilesStore = useModelProfilesStore()
const providerLogos = import.meta.glob<string>('../assets/model-providers/*.svg', { eager: true, query: '?url', import: 'default' })
function providerLogo(id: string): string | undefined {
  return providerLogos[`../assets/model-providers/${id}.svg`]
}
const { confirm } = useConfirm()
const formElement = ref<HTMLFormElement | null>(null)
const nameInput = ref<HTMLInputElement | null>(null)
const localError = ref('')
const baseline = ref('')
const taskError = ref('')
const taskSaved = ref(false)
const undoBindings = ref<ModelTaskBindings>()
const taskSavePending = ref(false)
const initialized = ref(false)
const drawerNotice = ref('')
const accountNotice = ref('')
const drawerFeedback = ref<HTMLElement>()
const executionStatus = ref<ModelExecutionStatus | null>(null)
const executionStatusState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const executionStatusError = ref('')
const taskBindingsDraft = ref<ModelTaskBindings>({
  question_generation: { profile_name: null, model: '', reasoning_effort: null },
  general: { profile_name: null, model: '', reasoning_effort: null },
})
const taskRows = [
  {
    key: 'general', title: '通用模型',
    features: ['姓名识别与客观题识别', 'AI 批改与原卷诊断', '题库标注与判定点', '训练目标、干扰项分析与掌握判据', '知识点关联', '章节题型整理', '评分标准生成', 'AI 补答案', '错因整理', '班级与个人报告', '训练回收批改'],
  },
  {
    key: 'question_generation', title: '命题模型',
    features: ['数学变式与替换题', '生成答案和解析', '修正题目结构', '独立求解，核查题目条件和范围'],
  },
] as const

function taskAccount(task: ModelTaskKey) {
  return profilesStore.profiles.find(profile => profile.name === taskBindingsDraft.value[task].profile_name)
}

function taskPreset(task: ModelTaskKey) {
  return profilesStore.providerPresets[taskAccount(task)?.provider_id ?? '']
}

const modelPopup = { ...controlPopupProps, attach: attachControlPopup, destroyOnClose: true }
const modelInput = { maxlength: MODEL_PROFILE_LIMITS.model, showLimitNumber: false, spellCheck: false }
function modelSuggestions(preset: ProviderPreset | undefined, account: ModelProfile | null | undefined, input: string) {
  const models = new Set(Object.keys(preset?.models ?? {}))
  if (account) {
    for (const name of [account.grading_model, account.ocr_model, account.config_model]) {
      if (name) models.add(name)
    }
    for (const binding of Object.values(profilesStore.taskBindings)) {
      if (binding.profile_name === account.name && binding.model) models.add(binding.model)
    }
  }
  const value = input.trim()
  const options = [...models]
  if (models.has(value)) return options
  const query = value.toLowerCase()
  const matches = options.filter(name => name.toLowerCase().includes(query))
  return matches.length ? matches : undefined
}

function modelUsageNote(preset: ProviderPreset | undefined, value: string): string {
  if (!preset) return ''
  if (preset.schema_text_only) return '严格输出仅适用于纯文字，带图请求不会发送。'
  const model = value.trim()
  const textOnly = preset.text_only_models.includes(model)
  if (preset.schema_in_prompt) {
    let input = ''
    if (Object.hasOwn(preset.models, model)) input = textOnly ? '该模型仅支持文字。' : '可以读答卷图片。'
    return input + '本机逐字段检查智谱的首份回复，格式错误时停止。'
  }
  return textOnly ? '仅支持纯文字，带图任务无法使用。' : ''
}

function reasoningOptions(task: ModelTaskKey): ReasoningEffort[] {
  const levels = taskPreset(task)?.models[taskBindingsDraft.value[task].model.trim()]
  return Array.isArray(levels) ? levels : []
}

function chooseTaskModel(task: ModelTaskKey, value: string) {
  const binding = taskBindingsDraft.value[task]
  binding.model = value
  if (taskAccount(task)?.provider_id !== 'custom' && !reasoningOptions(task).some(level => level === binding.reasoning_effort)) {
    binding.reasoning_effort = null
  }
}

function chooseTaskAccount(task: ModelTaskKey, name: string) {
  const binding = taskBindingsDraft.value[task]
  const previous = taskAccount(task)
  binding.profile_name = name
  const account = taskAccount(task)
  const newProvider = !account || account.provider_id !== previous?.provider_id || account.provider_id === 'custom'
  if (newProvider) {
    binding.reasoning_effort = null
  }
  const previousDefault = task === 'general' ? previous?.grading_model : previous?.config_model
  if (newProvider || binding.model === previousDefault) {
    chooseTaskModel(task, (task === 'general' ? account?.grading_model : account?.config_model)
      || Object.keys(taskPreset(task)?.models ?? {})[0] || '')
  }
}

function setReasoningEffort(task: ModelTaskKey, value: unknown): void {
  taskBindingsDraft.value[task].reasoning_effort = reasoningOptions(task).find(level => level === value) ?? null
}
const viewedName = ref<string | null>(null)
const viewedProfile = computed(() =>
  profilesStore.profiles.find(profile => profile.name === viewedName.value)
    ?? profilesStore.activeProfile ?? profilesStore.profiles[0],
)
const accountIcons = [Server, Boxes, Cpu, Layers]

function taskCount(name: string) {
  return taskRows.filter(row => taskAccount(row.key)?.name === name).length
}
function assigned(key: ModelTaskKey) {
  return !!viewedProfile.value && taskAccount(key)?.name === viewedProfile.value.name
}

let executionStatusController: AbortController | null = null

const draft = reactive<ModelProfileDraft>({
  sourceName: null,
  providerId: 'openai',
  protocol: 'responses',
  relay: false,
  name: '',
  baseUrl: '',
  apiKey: '',
  hasApiKey: false,
  defaultModel: '',
  configBaseUrl: '',
  configApiKey: '',
  hasConfigApiKey: false,
  classTeacherModel: '',
  requestSpeedMode: 'automatic',
  maxConcurrentRequests: 20,
  requestsPerMinute: 1000,
  maxAutoRetries: null,
  requestTimeoutSeconds: null,
})

const draftPreset = computed(() => profilesStore.providerPresets[draft.providerId])
const relayAddress = ref('')
function draftSnapshot(): string { return JSON.stringify(draft) }

function suggestName(provider: string, relay: boolean): string {
  const channel = provider === 'qwen' ? ' · 其他地址' : ' · 中转'
  const base = (profilesStore.providerPresets[provider]?.name ?? '自定义') + (relay ? channel : '')
  const names = new Set(profilesStore.profiles.map(profile => profile.name))
  let suggestion = base
  for (let suffix = 2; names.has(suggestion); suffix++) suggestion = base + ' ' + suffix
  return suggestion
}

function chooseProvider(provider: string) {
  const preset = profilesStore.providerPresets[provider]
  if (!preset) return
  const model = Object.keys(preset.models)[0] ?? ''
  Object.assign(draft, { providerId: provider, protocol: preset.protocol, relay: false,
    name: suggestName(provider, false), baseUrl: preset.base_url, apiKey: '',
    defaultModel: model })
  relayAddress.value = ''
  localError.value = ''
}

function chooseChannel(relay: boolean) {
  if (relay === draft.relay) return
  if (!draft.sourceName && draft.name === suggestName(draft.providerId, draft.relay)) {
    draft.name = suggestName(draft.providerId, relay)
  }
  if (draft.relay) relayAddress.value = draft.baseUrl
  draft.baseUrl = relay ? relayAddress.value : draftPreset.value?.base_url ?? ''
  draft.relay = relay
}

baseline.value = draftSnapshot()

const isNew = computed(() => draft.sourceName === null)
const isDirty = computed(() => draftSnapshot() !== baseline.value)
const bindingsDirty = computed(() => initialized.value && JSON.stringify(taskBindingsDraft.value) !== JSON.stringify(profilesStore.taskBindings))
watch(taskBindingsDraft, () => {
  taskError.value = ''
  taskSaved.value = false
  undoBindings.value = undefined
}, { deep: true, flush: 'sync' })
function revertBindings() {
  if (isBusy.value) return
  if (undoBindings.value) {
    taskBindingsDraft.value = undoBindings.value
    return
  }
  const edits = taskBindingsDraft.value
  taskBindingsDraft.value = copyModelTaskBindings(profilesStore.taskBindings)
  undoBindings.value = edits
}

// 账号操作会返回整份配置。仅合并未编辑的任务，避免丢掉另一栏尚未保存的选择。
function retainTaskEdits() {
  const edited = taskRows.filter(({ key }) => initialized.value &&
    JSON.stringify(taskBindingsDraft.value[key]) !== JSON.stringify(profilesStore.taskBindings[key]))
  return () => {
    const next = copyModelTaskBindings(profilesStore.taskBindings)
    for (const { key } of edited) {
      const binding = taskBindingsDraft.value[key]
      if (!binding.profile_name || taskAccount(key)) next[key] = binding
    }
    taskBindingsDraft.value = next
  }
}
const hasUnsavedChanges = computed(() => isDirty.value || bindingsDirty.value)
defineExpose({ hasUnsavedChanges })
onBeforeRouteLeave(async () => !hasUnsavedChanges.value || await confirm({
  title: '离开 AI 服务设置？',
  message: 'AI 服务还有未保存修改。离开后会丢失这些修改。',
  confirmLabel: '离开',
  danger: true,
}))
function hostname(url: string): string { try { return new URL(url).host } catch { return url } }
async function loadAccountStatuses() {
  await Promise.all(profilesStore.profiles.map(async profile => {
    try {
      const status = await modelProfilesApi.getExecutionStatus(profile.name, accountController.signal)
      if (!accountController.signal.aborted) accountStatuses.value[profile.name] = status
    } catch { /* Runtime information is optional; profile editing remains available. */ }
  }))
}
async function closeDrawer(value = false) {
  if (value || isBusy.value) return
  if (!await confirmDiscard({
    title: '关闭编辑？',
    message: '当前表单有未保存修改。关闭会丢弃这些修改。',
    confirmLabel: '关闭',
  })) return
  drawerOpen.value = false
  resetExecutionStatus()
  profilesStore.clearMessages()
  if (profilesStore.selectedProfile) applyProfile(profilesStore.selectedProfile)
  else applyBlankProfile()
}
const isBusy = computed(() => profilesStore.operationState !== 'idle')
watch([localError, () => profilesStore.errorMessage, drawerNotice], async () => {
  if (!drawerOpen.value) return
  await nextTick()
  drawerFeedback.value?.scrollIntoView({ block: 'nearest' })
})
const isCurrent = computed(() => (
  draft.sourceName !== null
  && draft.sourceName === profilesStore.activeProfileName
))
const canActivate = computed(() => (
  draft.sourceName !== null
  && !isCurrent.value
  && !isBusy.value
))
const requestSpeedSummary = computed(() => {
  if (draft.requestSpeedMode === 'conservative') {
    return '同时处理 1 个请求，每分钟最多启动 60 个请求。'
  }
  if (draft.requestSpeedMode === 'custom') {
    return `同时最多 ${draft.maxConcurrentRequests} 个请求，`
      + `每分钟最多启动 ${draft.requestsPerMinute} 个请求。`
  }
  return '从 6 个同时请求起步，稳定后逐步提高，最多 20 个；每分钟最多启动 1000 个请求。'
})
const executionLimitingMessage = computed(() => {
  if (executionStatus.value?.limiting_reason === 'provider_overload') {
    return '模型服务刚才返回了拥堵或限流，系统已自动降低同时请求数。'
  }
  if (executionStatus.value?.limiting_reason === 'recovering') {
    return '模型服务正在恢复稳定，系统会逐步提高同时请求数。'
  }
  return '当前按照已保存的请求速度方案运行。'
})

function resetExecutionStatus(): void {
  executionStatusController?.abort()
  executionStatusController = null
  executionStatus.value = null
  executionStatusState.value = 'idle'
  executionStatusError.value = ''
}

async function loadExecutionStatus(
  profileName: string | null = draft.sourceName,
): Promise<void> {
  executionStatusController?.abort()
  if (profileName === null) {
    resetExecutionStatus()
    return
  }
  const controller = new AbortController()
  executionStatusController = controller
  executionStatusState.value = 'loading'
  executionStatusError.value = ''
  try {
    const status = await modelProfilesApi.getExecutionStatus(
      profileName,
      controller.signal,
    )
    if (controller.signal.aborted || draft.sourceName !== profileName) return
    accountStatuses.value[profileName] = status
    executionStatus.value = status
    executionStatusState.value = 'ready'
  } catch (error) {
    if (controller.signal.aborted || draft.sourceName !== profileName) return
    executionStatus.value = null
    executionStatusState.value = 'error'
    executionStatusError.value = error instanceof Error
      ? error.message
      : '当前运行状态没有读取成功。'
  } finally {
    if (executionStatusController === controller) {
      executionStatusController = null
    }
  }
}

function applyProfile(profile: ModelProfile): void {
  const official = profilesStore.providerPresets[profile.provider_id]?.base_url
  const relay = !!official && profile.base_url.replace(/\/+$/, '') !== official
  relayAddress.value = relay ? profile.base_url : ''
  Object.assign(draft, {
    sourceName: profile.name,
    providerId: profile.provider_id,
    protocol: profile.api_protocol,
    relay,
    name: profile.name,
    baseUrl: profile.base_url,
    apiKey: '',
    hasApiKey: profile.has_api_key,
    defaultModel: profile.grading_model,
    configBaseUrl: profile.config_base_url,
    configApiKey: '',
    hasConfigApiKey: profile.has_config_api_key,
    classTeacherModel: profile.class_teacher_model,
    requestSpeedMode: profile.request_speed_mode,
    maxConcurrentRequests: profile.max_concurrent_requests,
    requestsPerMinute: profile.requests_per_minute,
    maxAutoRetries: profile.max_auto_retries,
    requestTimeoutSeconds: profile.request_timeout_seconds,
  } satisfies ModelProfileDraft)
  localError.value = ''
  baseline.value = draftSnapshot()
}

function applyBlankProfile(): void {
  Object.assign(draft, {
    sourceName: null,
    providerId: 'openai',
    protocol: 'responses',
    relay: false,
    name: '',
    baseUrl: '',
    apiKey: '',
    hasApiKey: false,
    defaultModel: '',
    configBaseUrl: '',
    configApiKey: '',
    hasConfigApiKey: false,
    classTeacherModel: '',
    requestSpeedMode: 'automatic',
    maxConcurrentRequests: 20,
    requestsPerMinute: 1000,
    maxAutoRetries: null,
    requestTimeoutSeconds: null,
  } satisfies ModelProfileDraft)
  localError.value = ''
  baseline.value = draftSnapshot()
}

function syncFromSelection(): void {
  viewedName.value = profilesStore.taskBindings.general.profile_name ?? profilesStore.activeProfileName
  initialized.value = true
  taskBindingsDraft.value = copyModelTaskBindings(profilesStore.taskBindings)
  if (profilesStore.selectedProfile) {
    applyProfile(profilesStore.selectedProfile)
  } else {
    applyBlankProfile()
  }
}

async function saveTaskBindings(): Promise<void> {
  if (isBusy.value || !bindingsDirty.value || !profilesStore.profiles.length) return
  taskError.value = ''
  for (const row of taskRows) {
    const effort = taskBindingsDraft.value[row.key].reasoning_effort
    if (effort && taskAccount(row.key)?.provider_id !== 'custom' && !reasoningOptions(row.key).some(level => level === effort)) {
      taskError.value = `${row.title}所选服务或模型不支持 ${effort}。请选择可用档位或服务默认。`
      return
    }
  }
  taskSavePending.value = true
  try {
    if (await profilesStore.saveTaskBindings(taskBindingsDraft.value)) {
      taskBindingsDraft.value = copyModelTaskBindings(profilesStore.taskBindings)
      taskSaved.value = true
    } else {
      taskError.value = profilesStore.errorMessage
      profilesStore.clearMessages()
    }
  } finally { taskSavePending.value = false }
}

async function confirmDiscard(options: { title: string; message: string; confirmLabel: string }): Promise<boolean> {
  return !isDirty.value || await confirm({ ...options, danger: true })
}

async function chooseProfile(profile: ModelProfile): Promise<void> {
  if (
    !await confirmDiscard({
      title: '切换配置？',
      message: '当前表单有未保存修改。切换配置会丢弃这些修改。',
      confirmLabel: '切换',
    })
  ) return
  accountNotice.value = ''
  drawerNotice.value = ''
  drawerOpen.value = true
  profilesStore.selectProfile(profile.name)
  applyProfile(profile)
  resetExecutionStatus()
  void loadExecutionStatus(profile.name)
}

async function beginNewProfile(): Promise<void> {
  if (!await confirmDiscard({
    title: '新建配置？',
    message: '当前表单有未保存修改。新建配置会丢弃这些修改。',
    confirmLabel: '新建',
  })) {
    return
  }
  accountNotice.value = ''
  drawerNotice.value = ''
  drawerOpen.value = true
  profilesStore.selectProfile(null)
  applyBlankProfile()
  chooseProvider('openai')
  baseline.value = draftSnapshot()
  resetExecutionStatus()
  await nextTick()
  nameInput.value?.focus()
}

function toUpsertInput(): ModelProfileUpsertInput {
  const rawRetries = draft.maxAutoRetries as number | null | '' | undefined
  const rawTimeout =
    draft.requestTimeoutSeconds as number | null | '' | undefined
  const saved = profilesStore.selectedProfile
  const model = draft.defaultModel.trim()
  function inheritedModel(previous = '') {
    if (previous && previous !== saved?.grading_model) return previous
    return model === saved?.grading_model ? previous : model
  }
  return {
    name: draft.name,
    provider_id: draft.providerId,
    api_protocol: draft.protocol,
    base_url: draft.baseUrl,
    api_key: draft.apiKey,
    ocr_model: inheritedModel(saved?.ocr_model),
    grading_model: model,
    config_base_url: draft.configBaseUrl,
    config_api_key: draft.configApiKey,
    config_model: saved && (saved.config_base_url || saved.has_config_api_key)
      ? saved.config_model : inheritedModel(saved?.config_model),
    class_teacher_model: draft.classTeacherModel,
    request_speed_mode: draft.requestSpeedMode,
    max_concurrent_requests: draft.maxConcurrentRequests,
    requests_per_minute: draft.requestsPerMinute,
    max_auto_retries: rawRetries === '' || rawRetries === undefined
      ? null
      : rawRetries,
    request_timeout_seconds: rawTimeout === '' || rawTimeout === undefined
      ? null
      : rawTimeout,
  }
}

async function saveProfile(): Promise<void> {
  if (isBusy.value || !isDirty.value) return
  localError.value = ''
  drawerNotice.value = ''
  profilesStore.clearMessages()
  if (!formElement.value?.reportValidity()) return
  if (isNew.value && draft.apiKey.trim() === '') {
    localError.value = '新配置需要填写 API 密钥。'
    return
  }
  if (draft.providerId !== 'custom' && (isNew.value || profilesStore.selectedProfile?.grading_model) && !draft.defaultModel.trim()) {
    localError.value = '请选择或输入默认模型名。'
    return
  }
  const mergeTasks = retainTaskEdits()
  const saved = await profilesStore.saveProfile(
    draft.sourceName,
    toUpsertInput(),
  )
  if (saved) {
    applyProfile(saved)
    viewedName.value = saved.name
    mergeTasks()
    accountNotice.value = profilesStore.noticeMessage
    resetExecutionStatus()
    drawerOpen.value = false
    void loadAccountStatuses()
  }
}

async function activateProfile(): Promise<void> {
  if (draft.sourceName === null || !canActivate.value) return
  if (
    isDirty.value
    && !await confirm({
      title: '设为默认服务？',
      message: '当前表单有未保存修改。切换当前配置会使用已经保存的版本，并丢弃这些修改。',
      confirmLabel: '切换',
      danger: true,
    })
  ) return
  if (isDirty.value) {
    const saved = profilesStore.profiles.find(
      ({ name }) => name === draft.sourceName,
    )
    if (saved) applyProfile(saved)
  }
  const mergeTasks = retainTaskEdits()
  drawerNotice.value = ''
  if (await profilesStore.activateProfile(draft.sourceName)) {
    mergeTasks()
    drawerNotice.value = profilesStore.noticeMessage
    accountNotice.value = drawerNotice.value
    void loadExecutionStatus(draft.sourceName)
    void loadAccountStatuses()
  }
}

async function deleteProfile(profile?: ModelProfile): Promise<void> {
  const name = profile?.name ?? draft.sourceName
  if (name === null || isBusy.value) return
  const losesDraft = taskRows.some(({ key }) => taskBindingsDraft.value[key].profile_name === name &&
    JSON.stringify(taskBindingsDraft.value[key]) !== JSON.stringify(profilesStore.taskBindings[key]))
  if (!await confirm({
    title: `永久删除模型配置“${name}”？`,
    message: '删除后，通用模型可能改用剩余账号。使用此账号的命题模型会取消分配，直至重新选择。'
      + (losesDraft ? '使用这个账号的未保存任务设置也会丢失。' : ''),
    confirmLabel: '彻底删除',
    danger: true,
  })) return
  const mergeTasks = retainTaskEdits()
  accountNotice.value = ''
  if (!await profilesStore.deleteProfile(name)) return
  mergeTasks()
  if (profilesStore.selectedProfile) applyProfile(profilesStore.selectedProfile)
  else applyBlankProfile()
  accountNotice.value = profilesStore.noticeMessage
  drawerOpen.value = false
  void loadAccountStatuses()
}

async function reloadProfiles(): Promise<void> {
  if (isBusy.value || (hasUnsavedChanges.value && !await confirm({
    title: '重新加载？',
    message: '重新加载会丢弃未保存的任务模型和账号修改。',
    confirmLabel: '重新加载',
    danger: true,
  }))) return
  accountNotice.value = ''
  const loaded = await profilesStore.load()
  if (loaded) {
    syncFromSelection()
    void loadAccountStatuses()
  }
}

function handleBeforeUnload(event: BeforeUnloadEvent): void {
  if (!hasUnsavedChanges.value) return
  event.preventDefault()
  event.returnValue = ''
}

onMounted(async () => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  const loaded = await profilesStore.load()
  if (loaded) {
    syncFromSelection()
    void loadAccountStatuses()
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', handleBeforeUnload)
  executionStatusController?.abort()
  accountController.abort()
})
</script>
<template>
  <article class="model-profiles-view" aria-label="AI 服务">
    <div v-if="profilesStore.loadState === 'error' || profilesStore.loadState === 'loading' || !initialized" class="settings-model-feedback">
      <StatePanel v-if="profilesStore.loadState === 'error'" kind="error" compact title="服务列表暂时无法读取"
        :description="profilesStore.errorMessage" retry-label="重新加载" @retry="reloadProfiles" />
      <StatePanel v-else kind="loading" compact title="正在读取本机 AI 服务…" />
    </div>
    <div v-else class="model-profiles-layout" @keydown.ctrl.s.exact.prevent="saveTaskBindings">
      <section class="settings-panel model-service-accounts" aria-labelledby="model-accounts-title">
        <header class="model-section-heading">
          <h2 id="model-accounts-title" tabindex="-1">服务账号<span>{{ profilesStore.profiles.length }}</span></h2>
          <AppButton variant="secondary" size="small" :disabled="isBusy" @click="beginNewProfile"><Plus :size="15" />添加服务</AppButton>
          <FeedbackBanner v-if="profilesStore.errorMessage && !drawerOpen" tone="error" :description="profilesStore.errorMessage" action-label="重新加载" @action="reloadProfiles" />
          <FeedbackBanner v-if="accountNotice && !drawerOpen" tone="success" :description="accountNotice" dismissible @dismiss="accountNotice = ''" />
        </header>
        <StatePanel v-if="!profilesStore.profiles.length" kind="empty" compact title="还没有服务账号" description="添加第一个服务后，它会成为默认服务。之后可为两组任务分别选择模型。" />
        <div v-else class="model-accounts">
          <div v-for="(profile, index) in profilesStore.profiles" :key="profile.name"
            class="model-account-row" :class="{ 'is-current': viewedProfile?.name === profile.name }">
            <button type="button" class="model-account-pick app-choice-mark" :aria-pressed="viewedProfile?.name === profile.name"
              :title="'查看 ' + profile.name + ' 的分工'" @click="viewedName = profile.name">
              <span class="model-avatar">
                <img v-if="profile.provider_id !== 'custom' && providerLogo(profile.provider_id)" class="provider-logo provider-logo--small" :src="providerLogo(profile.provider_id)" alt="">
                <component :is="accountIcons[index % accountIcons.length]" v-else :size="18" />
              </span>
              <span class="model-account-details">
                <span class="model-account-name">
                  <strong>{{ profile.name }}</strong>
                  <span v-if="profile.name === profilesStore.activeProfileName" class="model-default">默认</span>
                </span>
                <span class="model-host">{{ hostname(profile.base_url) || '自定义服务' }}</span>
                <span v-if="accountStatuses[profile.name] && (accountStatuses[profile.name]!.active || accountStatuses[profile.name]!.queued)" class="model-account-runtime">
                  运行中 {{ accountStatuses[profile.name]!.active }} 个请求，排队 {{ accountStatuses[profile.name]!.queued }} 个
                </span>
              </span>
              <span class="model-task-count">{{ taskCount(profile.name) }} 组任务</span>
            </button>
            <AppIconButton :label="'编辑 ' + profile.name" :icon="Pencil" size="small" :disabled="isBusy" @click="chooseProfile(profile)" />
          </div>
        </div>
      </section>
      <section class="settings-panel model-task-routing" aria-labelledby="model-task-routing-title">
        <header class="model-section-heading">
          <h2 id="model-task-routing-title">账号分工</h2>
          <div v-if="viewedProfile" class="settings-inline model-task-actions">
            <span role="status" class="settings-note" :class="{ 'settings-saved': taskSaved }">{{ taskSavePending ? '正在保存…' : bindingsDirty ? '未保存' : taskSaved ? '已保存' : '' }}</span>
            <AppButton v-if="bindingsDirty || undoBindings" variant="ghost" size="small" :disabled="isBusy" @click="revertBindings">
              <Undo2 :size="14" />{{ undoBindings ? '恢复修改' : '撤销' }}
            </AppButton>
            <AppButton variant="primary" size="small" title="保存任务模型（Ctrl+S）" :loading="taskSavePending" loading-label="正在保存任务模型"
              :disabled="isBusy || !bindingsDirty" @click="saveTaskBindings"><Check :size="15" />保存修改</AppButton>
          </div>
          <FeedbackBanner v-if="taskError" tone="error" :description="taskError" action-label="重新加载" @action="reloadProfiles" />
        </header>
        <template v-if="viewedProfile">
          <FeedbackBanner v-if="!taskBindingsDraft.general.profile_name" tone="warning" description="原有模型分工不一致或账号已失效。请选择负责日常工作的通用模型，保存前不会覆盖旧配置。" />
          <div class="model-account-info">
            <div>
              <h3>{{ viewedProfile.name }}</h3>
              <p>{{ hostname(viewedProfile.base_url) || '自定义服务' }}　·　<span :class="{ 'model-no-key': !viewedProfile.has_api_key }">{{ viewedProfile.has_api_key ? '密钥已保存' : '未保存密钥' }}</span>　·　{{ taskCount(viewedProfile.name) }} 组任务</p>
            </div>
            <AppButton size="small" variant="secondary" :disabled="isBusy" @click="chooseProfile(viewedProfile)">编辑账号</AppButton>
            <AppIconButton :label="'删除 ' + viewedProfile.name" :icon="Trash2" size="small" class="is-danger" :disabled="isBusy" @click="deleteProfile(viewedProfile)" />
          </div>
          <div v-for="row in taskRows" :key="row.key" class="model-task-group" role="group" :aria-labelledby="'model-task-' + row.key + '-title'">
            <div class="model-task-intro">
              <span class="model-avatar" :class="{ 'is-content': row.key !== 'general' }">
                <component :is="row.key === 'general' ? FilePenLine : BookOpenCheck" :size="20" />
              </span>
              <div>
                <h3 :id="'model-task-' + row.key + '-title'">{{ row.title }}</h3>
                <div class="model-task-summary">
                  {{ row.key === 'general' ? '识别、批改、标注、分析与报告' : '生成数学题和独立验题，建议选强推理模型' }}
                  <AppHelpTooltip :label="row.title + '包含的任务'"><ul class="model-task-features"><li v-for="feature in row.features" :key="feature">{{ feature }}</li></ul></AppHelpTooltip>
                </div>
                <div v-if="row.key === 'question_generation' && !profilesStore.mathGenerationEnabled && taskAccount(row.key)"
                  class="model-task-summary">系统暂未开启真实命题，可以先保存分配。</div>
              </div>
            </div>
            <div v-if="assigned(row.key)" class="model-reassign">
              <span class="model-assigned"><CircleCheck :size="16" />已分配</span>
              <AppButton v-if="row.key === 'question_generation'" variant="ghost" size="small"
                :disabled="isBusy" @click="taskBindingsDraft.question_generation = { profile_name: null, model: '', reasoning_effort: null }">取消分配</AppButton>
            </div>
            <div v-else class="model-reassign">
              <span v-if="taskAccount(row.key)">当前由 {{ taskAccount(row.key)?.name }} 负责</span>
              <span v-else-if="row.key === 'question_generation'">可选 · 未启用</span>
              <AppButton size="small" variant="secondary" :disabled="isBusy" @click="chooseTaskAccount(row.key, viewedProfile.name)">分配给此账号</AppButton>
            </div>
            <div class="model-task-field">
              <label :for="`model-task-${row.key}-model`">模型（可手填）</label>
              <TAutoComplete v-if="taskAccount(row.key) && taskAccount(row.key)?.provider_id !== 'custom'" v-select-input
                :id="`model-task-${row.key}-model`" class="app-autocomplete" :value="taskBindingsDraft[row.key].model" :aria-label="`${row.title}使用的模型`"
                :options="modelSuggestions(taskPreset(row.key), taskAccount(row.key), taskBindingsDraft[row.key].model)"
                :filterable="false" :popup-props="modelPopup" :input-props="modelInput" :disabled="isBusy || !assigned(row.key)"
                placeholder="选择或输入模型名" @change="chooseTaskModel(row.key, $event)" />
              <input v-else :id="`model-task-${row.key}-model`" v-model.trim="taskBindingsDraft[row.key].model" class="app-input"
                :aria-label="`${row.title}使用的模型`" :maxlength="MODEL_PROFILE_LIMITS.model" :disabled="isBusy || !assigned(row.key)" placeholder="填写模型名称">
              <small v-if="modelUsageNote(taskPreset(row.key), taskBindingsDraft[row.key].model)" class="model-limit-note">{{ modelUsageNote(taskPreset(row.key), taskBindingsDraft[row.key].model) }}</small>
            </div>
            <div class="model-task-field">
              <label :for="`model-task-${row.key}-reasoning`">思考强度</label>
              <input v-if="taskAccount(row.key)?.provider_id === 'custom'" :id="`model-task-${row.key}-reasoning`" class="app-input" :aria-label="`${row.title}的思考强度`"
                :value="taskBindingsDraft[row.key].reasoning_effort ?? ''" :disabled="isBusy || !assigned(row.key)" maxlength="40" placeholder="留空用服务默认"
                @input="taskBindingsDraft[row.key].reasoning_effort = ($event.target as HTMLInputElement).value.trim() || null">
              <TSelect v-else v-select-input :id="`model-task-${row.key}-reasoning`" :value="taskBindingsDraft[row.key].reasoning_effort ?? 'default'"
                :aria-label="`${row.title}的思考强度`"
                :disabled="isBusy || !assigned(row.key) || (!reasoningOptions(row.key).length && !taskBindingsDraft[row.key].reasoning_effort)"
                @change="setReasoningEffort(row.key, $event)">
                <TOption value="default" label="服务默认" />
                <TOption v-for="level in reasoningOptions(row.key)" :key="level" :value="level" :label="REASONING_EFFORT_LABELS[level]" />
              </TSelect>
            </div>
          </div>
        </template>
        <StatePanel v-else kind="empty" compact title="请先添加服务账号" />
        <p class="settings-note model-task-note"><Info :size="15" />保存设置不会调用 AI，也不会产生费用。实际执行任务时，服务商可能收费。</p>
      </section>
    </div>
    <Sheet :open="drawerOpen" @update:open="closeDrawer">
      <SheetContent class="settings-drawer model-provider-drawer" :aria-describedby="undefined" @interact-outside="event => { if (isBusy) event.preventDefault() }" @escape-key-down="event => { if (isBusy) event.preventDefault() }">
        <SheetHeader class="settings-drawer__header"><SheetTitle>{{ isNew ? '添加服务' : '编辑服务' }}</SheetTitle></SheetHeader>
        <form ref="formElement" class="settings-drawer__form" @submit.prevent="saveProfile" @keydown.ctrl.s.exact.prevent="saveProfile">
          <div class="settings-drawer__body">
            <fieldset v-if="isNew" class="provider-picker">
              <legend>服务商</legend>
              <div class="provider-options">
                <button v-for="(preset, id) in profilesStore.providerPresets" :key="id" type="button"
                  class="provider-option" :aria-pressed="draft.providerId === id" :disabled="isBusy" @click="id !== draft.providerId && chooseProvider(id)">
                  <img v-if="id !== 'custom'" :src="providerLogo(id)" alt="" class="provider-logo">
                  <span v-else class="provider-custom-mark" aria-hidden="true"><Plus :size="16" /></span>
                  <span>{{ preset.name }}</span>
                </button>
              </div>
            </fieldset>
            <div v-else class="provider-heading">
              <img v-if="draft.providerId !== 'custom'" :src="providerLogo(draft.providerId)" class="provider-logo" alt="">
              <strong>{{ draftPreset?.name }}</strong>
            </div>
            <div class="settings-field-pair model-account-connection">
            <label class="settings-field"><span>账号名称</span><input ref="nameInput" v-model="draft.name" class="app-input" name="profile-name" :maxlength="MODEL_PROFILE_LIMITS.name" :readonly="!isNew" :disabled="isBusy" required></label>
            <div v-if="draft.providerId !== 'custom'" class="settings-field">
              <span>连接渠道</span>
              <div class="app-segmented provider-channels" role="group" aria-label="连接渠道">
                <button type="button" :aria-pressed="!draft.relay" :disabled="isBusy" @click="chooseChannel(false)">官方直连</button>
                <button type="button" :aria-pressed="draft.relay" :disabled="isBusy" @click="chooseChannel(true)">{{ draft.providerId === 'qwen' ? '专属或中转地址' : '中转地址' }}</button>
              </div>
            </div>
            <label v-else class="settings-field"><span>接口格式</span>
              <TSelect v-select-input v-model="draft.protocol" aria-label="接口格式" name="api-protocol" :disabled="isBusy">
                <TOption v-for="(label, value) in PROTOCOL_LABELS" :key="value" :value="value" :label="label" />
              </TSelect>
            </label>
            </div>
            <label class="settings-field">
              <span>{{ draft.providerId === 'custom' || draft.relay ? '基础地址（Base URL）' : '官方地址' }}</span>
              <input v-model.trim="draft.baseUrl" class="app-input provider-url" name="base-url" type="url" placeholder="填写服务商提供的完整基础地址" :maxlength="MODEL_PROFILE_LIMITS.url" :disabled="isBusy" :readonly="draft.providerId !== 'custom' && !draft.relay" required>
              <small v-if="draft.relay && draft.providerId === 'qwen'">可填写百炼业务空间的专属基础地址（含 /compatible-mode/v1），或支持相同接口的中转地址。</small>
              <small v-else-if="draft.relay">请填支持 {{ PROTOCOL_LABELS[draft.protocol] }} 的中转地址，含版本前缀。若中转只提供其他格式，请选「自定义」。</small>
            </label>
            <label class="settings-field"><span>密钥</span><input v-model="draft.apiKey" class="app-input" name="api-key" type="password" autocomplete="new-password" :placeholder="draft.hasApiKey ? '已保存，留空不改' : '粘贴 API 密钥'" :maxlength="MODEL_PROFILE_LIMITS.apiKey" :disabled="isBusy" :required="isNew">
              <small v-if="draft.relay || draft.providerId === 'custom'" class="model-limit-note">调用时会把密钥和任务内容发送到填写的地址，请先核对地址。</small>
            </label>
            <label class="settings-field"><span>默认模型（可手填）</span>
              <TAutoComplete v-if="draft.providerId !== 'custom'" v-select-input v-model="draft.defaultModel"
                class="app-autocomplete" aria-label="默认模型" placeholder="选择或输入服务商提供的模型名"
                :options="modelSuggestions(draftPreset, profilesStore.selectedProfile, draft.defaultModel)"
                :filterable="false" :popup-props="modelPopup" :input-props="{ ...modelInput, name: 'default-model' }"
                :disabled="isBusy" @keydown.enter.prevent />
              <input v-else v-model.trim="draft.defaultModel" class="app-input" name="default-model" aria-label="默认模型"
                placeholder="填写服务商提供的模型 ID" :maxlength="MODEL_PROFILE_LIMITS.model" :disabled="isBusy">
            </label>
            <small v-if="modelUsageNote(draftPreset, draft.defaultModel)" class="model-limit-note">{{ modelUsageNote(draftPreset, draft.defaultModel) }}</small>
            <details class="settings-disclosure"><summary>高级<span>请求速度、重试与超时{{ isNew ? '' : '、运行状态' }}</span><ChevronDown :size="15" aria-hidden="true" /></summary><div class="model-advanced">
              <span class="settings-note">请求速度</span>
              <TRadio v-for="mode in (['automatic', 'conservative', 'custom'] as const)" :key="mode" class="settings-check" :checked="draft.requestSpeedMode === mode" @change="draft.requestSpeedMode = mode" name="request-speed-mode" :value="mode" :disabled="isBusy">{{ { automatic: '自动（推荐）', conservative: '保守', custom: '自定义' }[mode] }}</TRadio>
              <div v-if="draft.requestSpeedMode === 'custom'" class="settings-field-pair">
                <label class="settings-field"><span>同时请求数</span><input v-model.number="draft.maxConcurrentRequests" class="app-input" name="max-concurrent-requests" type="number" min="1" :max="MODEL_PROFILE_LIMITS.concurrentRequests" step="1" :disabled="isBusy" required></label>
                <label class="settings-field"><span>每分钟请求数</span><input v-model.number="draft.requestsPerMinute" class="app-input" name="requests-per-minute" type="number" min="1" :max="MODEL_PROFILE_LIMITS.requestsPerMinute" step="1" :disabled="isBusy" required></label>
              </div>
              <p class="settings-note">{{ requestSpeedSummary }}</p>
              <label class="settings-field"><span>失败自动重试次数</span><input v-model.number="draft.maxAutoRetries" class="app-input" name="max-auto-retries" type="number" min="0" :max="MODEL_PROFILE_LIMITS.maxAutoRetries" step="1" placeholder="默认" :disabled="isBusy"></label>
              <label class="settings-field"><span>等待超时（秒）</span><input v-model.number="draft.requestTimeoutSeconds" class="app-input" name="request-timeout-seconds" type="number" min="30" :max="MODEL_PROFILE_LIMITS.requestTimeoutSeconds" step="1" placeholder="默认" :disabled="isBusy"><small>30–{{ MODEL_PROFILE_LIMITS.requestTimeoutSeconds }} 秒</small></label>

              <section v-if="!isNew" aria-label="当前运行状态">
                <div class="settings-inline"><strong>当前运行状态</strong><AppButton variant="secondary" :disabled="executionStatusState === 'loading'" @click="loadExecutionStatus()">刷新</AppButton></div>
                <p v-if="executionStatusState === 'loading'" class="settings-note" role="status">正在读取运行状态…</p>
                <p v-if="executionStatus" class="settings-note">正在请求 {{ executionStatus.active }} · 排队 {{ executionStatus.queued }} · 当前同时上限 {{ executionStatus.effective_max_in_flight }} / {{ executionStatus.configured_max_in_flight }} · 峰值 {{ executionStatus.peak_active }} · 已发送 {{ executionStatus.physical_request_count }} 次</p>
                <p v-if="executionStatus" class="settings-note">{{ executionLimitingMessage }}</p><FeedbackBanner v-else-if="executionStatusError" tone="error" :description="executionStatusError" />
              </section>
              <AppButton v-if="!isNew" variant="secondary" :disabled="!canActivate" :loading="profilesStore.operationState === 'activating'" loading-label="正在切换默认服务" @click="activateProfile">{{ isCurrent ? '已是默认服务' : '设为默认服务（旧任务使用）' }}</AppButton>
            </div></details>
            <div v-if="localError || profilesStore.errorMessage || drawerNotice" ref="drawerFeedback">
              <FeedbackBanner v-if="localError || profilesStore.errorMessage" tone="error" :description="localError || profilesStore.errorMessage" />
              <FeedbackBanner v-else tone="success" :description="drawerNotice" />
            </div>
          </div>
          <footer class="settings-drawer__footer">
            <span class="settings-note" role="status">{{ isDirty ? '未保存 · ' : '' }}保存账号免费，不调用 AI。</span>
            <AppButton variant="secondary" :disabled="isBusy" @click="closeDrawer()">取消</AppButton>
            <AppButton variant="primary" type="submit" title="保存账号（Ctrl+S）" :disabled="!isDirty || isBusy" :loading="profilesStore.operationState === 'saving'" loading-label="正在保存 AI 服务">保存</AppButton>
          </footer>
        </form>
      </SheetContent>
    </Sheet>
  </article>
</template>
