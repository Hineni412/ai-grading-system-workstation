<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import { preferredScrollBehavior, vSelectInput } from '../../lib/utils'
import { ChevronDown, Download, History, RotateCw, X } from '@lucide/vue'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import {
  createTrainingFromAssembly,
  defaultPaperRules,
  type AssemblyExportSubmitFormat,
  type AssemblyRecord,
  type AssemblySection,
  type PaperRules,
} from '../../api/assembly'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { useAssemblyStore } from '../../stores/assembly'
import { TRAINING_QUESTION_COUNT_MIN, TRAINING_QUESTION_COUNT_MAX, validPaperQuestionCount } from '../../api/paper-rules'
import { useConfirm } from '../../composables/useConfirm'
import { useJobStore } from '../../stores/jobs'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AssemblyPaperSheet from '../question-assembly/AssemblyPaperSheet.vue'
import { useSheetSections } from '../question-assembly/assembly-sheet'
import { useAssemblyEdits } from '../question-assembly/assembly-edits'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from '../ui/sheet'

const route = useRoute()
const emit = defineEmits<{ pick: [] }>()
const router = useRouter()
const assembly = useAssemblyStore()
const { edit } = useAssemblyEdits()
const { confirm } = useConfirm()
const jobs = useJobStore()
const exportFormat = ref<AssemblyExportSubmitFormat>('docx')
const recordsOpen = ref(false)
const recordFilter = ref('')
const recordAction = ref<{ id: string; type: 'delete' | 'restore' } | null>(null)
const recordNotice = ref('')
const recordSearch = ref<HTMLInputElement | null>(null)
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short', hour12: false })
function recordDate(value: string) {
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? dateFormat.format(date) : ''
}
const filteredRecords = computed(() => {
  const text = recordFilter.value.trim().toLocaleLowerCase()
  return text ? assembly.records.filter(record =>
    [record.title, record.filename].some(value => value.toLocaleLowerCase().includes(text))) : assembly.records
})
function resetRecordFilter() {
  recordFilter.value = ''
  recordSearch.value?.focus()
}
async function refreshRecords() {
  recordNotice.value = ''
  const previousError = assembly.recordsState === 'error' ? assembly.message : ''
  await assembly.loadRecords()
  if (previousError && assembly.recordsState !== 'error' && assembly.saveState === 'idle'
    && assembly.message === previousError) assembly.message = ''
}
watch(recordsOpen, open => {
  if (!open) return
  recordFilter.value = ''
  void refreshRecords()
})

const { editableSections, sheetSections } = useSheetSections()

const currentJob = computed(() => assembly.exportJob)
const currentJobDone = computed(() => (
  currentJob.value !== null && TERMINAL_JOB_STATUSES.has(currentJob.value.status)
))
const cancellingJob = ref<number | null>(null)
async function cancelExport(id: number) {
  if (cancellingJob.value !== null || currentJobDone.value) return
  cancellingJob.value = id
  try {
    await jobs.cancel(id)
  } finally {
    cancellingJob.value = null
  }
}
const currentJobLabel = computed(() => currentJob.value ? {
  queued: '等待导出',
  running: '正在导出',
  paused: '导出已暂停',
  succeeded: '导出完成',
  failed: '导出失败',
  cancelled: '导出已取消',
}[currentJob.value.status] : '')

async function restoreRecord(recordId: string): Promise<void> {
  if (recordAction.value) return
  recordAction.value = { id: recordId, type: 'restore' }
  recordNotice.value = ''
  try {
    if (await assembly.restoreRecord(recordId)) {
      recordsOpen.value = false
      discardSettingsChanges()
      settingsMessage.value = ''
      sectionError.value = ''
      if (paperBody.value) paperBody.value.scrollTop = 0
    }
  } finally {
    recordAction.value = null
  }
}

// ---- 出卷设置（原「这张卷」右栏并入此面板） ----
const practiceRules = computed(() => (
  typeof assembly.draft.practice_rules === 'object' && assembly.draft.practice_rules
    ? assembly.draft.practice_rules
    : null
))
const rules = computed<PaperRules>(() => practiceRules.value ?? defaultPaperRules())
const isTraining = computed(() => rules.value.purpose === 'training')
const targetLabel = computed(() => {
  const kind = assembly.draft.assembly_context?.target_kind
  return kind === 'type' ? '题型' : kind === 'knowledge' ? '知识点' : kind === 'mixed' ? '训练目标' : '关键步骤'
})
const settings = ref(defaultPaperRules())
watch(() => JSON.stringify(rules.value), () => { settings.value = { ...rules.value } }, { immediate: true })
const rulesChanged = computed(() => JSON.stringify(settings.value) !== JSON.stringify(rules.value))
const violations = computed(() => assembly.draft.rule_violations ?? [])
const trainingCountOutOfRange = computed(() => isTraining.value
  && !validPaperQuestionCount('training', assembly.selectedQuestionCount))
const countNeedsAdjustment = computed(() => trainingCountOutOfRange.value
  || violations.value.some((violation) => violation.code === 'count'))
const settingsMessage = ref('')
const rulesOpen = ref(false)
const ruleChecks = computed(() => [
  { label: `目标 ${rules.value.question_count} 题`, warn: countNeedsAdjustment.value },
  { label: `同${targetLabel.value}最多 ${rules.value.max_questions_per_skill} 道`, warn: violations.value.some(v => v.code === 'skill') },
  { label: `解答题最多 ${rules.value.max_written_questions} 道`, warn: violations.value.some(v => v.code === 'written') },
  { label: `难度上限 ${rules.value.difficulty_max} 级`, warn: violations.value.some(v => v.code === 'difficulty') },
  { label: `排除近期 ${rules.value.recent_activity_count} 次原题`, warn: violations.value.some(v => v.code === 'recent') },
  { label: '排除相似题', warn: violations.value.some(v => v.code === 'similar') },
].filter(check => check.warn))

const rangeError = computed(() => {
  const value = settings.value
  const integer = (n: number, min: number, max = Infinity) => Number.isInteger(n) && n >= min && n <= max
  if (!validPaperQuestionCount(value.purpose, value.question_count)) {
    return value.purpose === 'training'
      ? `训练卷题数须为 ${TRAINING_QUESTION_COUNT_MIN}–${TRAINING_QUESTION_COUNT_MAX} 的整数。` : '每卷题数须为正整数。'
  }
  if (!integer(value.difficulty_max, 1, 10)) return '难度上限须为 1–10 的整数。'
  if (!integer(value.max_questions_per_skill, 1, value.question_count)) return `同一${targetLabel.value}的题数上限须为 1–${value.question_count} 的整数。`
  if (!integer(value.max_written_questions, 0, value.question_count)) return `解答题上限须为 0–${value.question_count} 的整数。`
  if (!integer(value.recent_activity_count, 0)) return '近期原题排除次数须为非负整数。'
  return ''
})

function discardSettingsChanges() {
  settings.value = { ...rules.value }
  settingsMessage.value = ''
}

let settingsRequest = 0
async function saveSettings(restore = false): Promise<void> {
  const request = ++settingsRequest
  settingsMessage.value = ''
  if (rangeError.value) return
  const save = () => assembly.save({
    ...assembly.draft,
    practice_rules: { ...settings.value },
    assembly_context: assembly.draft.assembly_context,
    title: assembly.draft.title,
  })
  const ok = await (restore ? edit('恢复默认', save) : save())
  if (ok && await assembly.whenSaved() && request === settingsRequest && !rulesChanged.value && !restore) {
    settingsMessage.value = '出卷设置已保存。'
  }
}

async function restoreDefaults(): Promise<void> {
  settings.value = defaultPaperRules()
  await saveSettings(true)
}

async function changePurpose(purpose: PaperRules['purpose']): Promise<void> {
  if (settings.value.purpose === purpose) return
  const current = settings.value
  const count = current.question_count === defaultPaperRules(current.purpose).question_count
    ? defaultPaperRules(purpose).question_count : current.question_count
  settings.value = { ...current, purpose, question_count: count }
  await saveSettings()
  if (rangeError.value) rulesOpen.value = true
}

watch(() => route.query.rules, (value) => {
  if (value !== '1') return
  rulesOpen.value = true
  void nextTick(() => document.getElementById('assembly-rules')?.scrollIntoView({ block: 'start', behavior: preferredScrollBehavior() }))
}, { immediate: true, flush: 'post' })

// ---- 生成训练卷（训练卷用途时替换导出面板） ----
const generating = ref(false)
const generateMessage = ref('')
const primaryReason = computed(() => (
  assembly.saveState !== 'idle'
    ? assembly.saveState === 'saving' ? '正在保存出卷设置，请稍候。' : assembly.message || '出卷设置尚未保存，请重试。'
    : rangeError.value
    ? rangeError.value
    : rulesChanged.value
      ? '出卷设置尚未保存，请重试。'
      : violations.value[0]?.message
        ?? (trainingCountOutOfRange.value
          ? `训练卷需要 ${TRAINING_QUESTION_COUNT_MIN}–${TRAINING_QUESTION_COUNT_MAX} 道题，请继续调整。`
          : '')
))

async function generate(): Promise<void> {
  if (generating.value) return
  generateMessage.value = ''
  generating.value = true
  try {
    if (!await assembly.whenSaved()) {
      generateMessage.value = assembly.message || '出卷设置尚未保存，请重试。'
      return
    }
    if (primaryReason.value) {
      generateMessage.value = primaryReason.value
      return
    }
    const draft = await createTrainingFromAssembly({
      class_ids: assembly.draft.assembly_context?.class_ids ?? [],
      draft_revision: assembly.draft.revision,
      rules: rules.value,
    })
    assembly.rememberTrainingDraft(draft.draft_id)
    await router.push({ path: '/training', query: { mode: 'paper', draft: draft.draft_id } })
  } catch {
    generateMessage.value = '训练卷未生成，请核对试卷与出卷设置后重试。'
  } finally {
    generating.value = false
  }
}

const paperBody = ref<HTMLElement | null>(null)
const sectionList = ref<HTMLElement | null>(null)
const sectionError = ref('')
function commitOnEnter(event: KeyboardEvent) {
  if (event.isComposing || !(event.target instanceof HTMLInputElement) || !event.target.matches('input.app-input')) return
  event.target.blur()
  event.target.focus({ preventScroll: true })
}
async function addSection() {
  const section: AssemblySection = {
    id: `section-${Date.now().toString(36)}`,
    title: `分节 ${editableSections.value.length + 1}`,
    question_ids: [],
  }
  sectionError.value = ''
  const pending = edit('添加分节', () => assembly.replaceSections([...editableSections.value, section]))
  await nextTick()
  const input = sectionList.value?.querySelector<HTMLInputElement>('div:last-child input')
  input?.focus()
  input?.select()
  await pending
}

function renameSection(target: AssemblySection, event: Event): void {
  const input = event.target as HTMLInputElement
  const cleanTitle = input.value.trim()
  input.value = cleanTitle || target.title
  sectionError.value = cleanTitle ? '' : '分节名称不能为空，已保留原名。'
  if (!cleanTitle || cleanTitle === target.title) return
  void edit('分节改名', () => assembly.replaceSections(editableSections.value.map(section =>
    section.id === target.id ? { ...section, title: cleanTitle } : section)))
}

async function removeSection(sectionId: string, index: number, event: MouseEvent) {
  const button = (event.currentTarget as HTMLElement).closest('section')?.querySelector('header button')
  sectionError.value = ''
  const pending = edit('删除分节', () => assembly.replaceSections(editableSections.value.filter(section => section.id !== sectionId)))
  await nextTick()
  const inputs = sectionList.value?.querySelectorAll('input')
  const next = inputs?.[index] ?? inputs?.[index - 1] ?? button
  if (next instanceof HTMLElement) next.focus()
  await pending
}

async function deleteRecord(record: AssemblyRecord): Promise<void> {
  if (recordAction.value) return
  const confirmed = await confirm({
    title: '删除这条导出记录？',
    message: `将删除“${record.title || record.filename}”的导出记录。已下载到其他位置的文件不受影响。`,
    confirmLabel: '删除',
    danger: true,
  })
  if (!confirmed) return
  recordAction.value = { id: record.id, type: 'delete' }
  recordNotice.value = ''
  try {
    if (await assembly.deleteRecord(record.id)) {
      recordNotice.value = '已删除这条导出记录。'
      recordSearch.value?.focus({ preventScroll: true })
    }
  } finally {
    recordAction.value = null
  }
}
</script>

<template>
  <Sheet v-model:open="recordsOpen">
  <div class="assembly-editor">
    <div class="assembly-editor__workspace">
      <aside class="assembly-editor-panel assembly-editor-panel--settings" @keydown.enter="commitOnEnter" aria-labelledby="assembly-settings-title">
        <header class="assembly-panel-heading">
          <div>
            <h2 id="assembly-settings-title">试卷设置</h2>
          </div>
        </header>

        <div v-if="practiceRules" class="assembly-purpose">
          <span class="assembly-purpose__caption">用途</span>
          <div class="app-segmented assembly-purpose__segmented" role="group" aria-label="出卷用途">
            <button type="button" :class="{ 'is-active': settings.purpose === 'training' }" :aria-pressed="settings.purpose === 'training'" @click="changePurpose('training')">训练卷</button>
            <button type="button" :class="{ 'is-active': settings.purpose === 'handout' }" :aria-pressed="settings.purpose === 'handout'" @click="changePurpose('handout')">讲义</button>
          </div>
          <p class="assembly-rules-note">{{ settings.purpose === 'training' ? '回收批改，更新掌握度。' : '只打印，不回收、不更新掌握度。' }}</p>
        </div>

        <div class="assembly-settings">
          <label>
            <span>试卷标题</span>
            <input class="app-input"
              :value="assembly.draft.title"
              maxlength="120"
              placeholder="如：九年级函数专项练习"
              @change="assembly.updateSettings({ title: ($event.target as HTMLInputElement).value })"
            >
          </label>
          <label>
            <span>副标题</span>
            <input class="app-input"
              :value="assembly.draft.header_text"
              maxlength="200"
              placeholder="如：限时 45 分钟"
              @change="assembly.updateSettings({ header_text: ($event.target as HTMLInputElement).value })"
            >
          </label>
          <label>
            <span>试题排版</span>
            <TSelect v-select-input class="app-select"
              :value="assembly.draft.layout_mode"
              @change="assembly.updateSettings({
                layout_mode: $event as string as 'sequential' | 'grouped_by_type' | 'sections',
              })"
            >
              <TOption value="sequential" label="按当前顺序" />
              <TOption value="grouped_by_type" label="按题型归组" />
              <TOption value="sections" label="按手动分节" />
            </TSelect>
          </label>
          <TCheckbox class="assembly-check" :checked="assembly.draft.include_answer"
            @change="checked => assembly.updateSettings({ include_answer: checked })">
            导出时包含答案
          </TCheckbox>
        </div>

        <details
          v-if="practiceRules"
          id="assembly-rules"
          class="assembly-rules"
          :open="rulesOpen"
          @toggle="rulesOpen = ($event.target as HTMLDetailsElement).open"
        >
          <summary>
            <ChevronDown :size="15" aria-hidden="true" />出卷设置
            <span v-if="rulesChanged" class="assembly-badge">未保存</span>
            <small>目标 {{ rules.question_count }} 题 · 同{{ targetLabel }} ≤ {{ rules.max_questions_per_skill }} · 解答 ≤ {{ rules.max_written_questions }}</small>
          </summary>
          <div class="assembly-rules-grid" @change="saveSettings()" @input="settingsMessage = ''"
            role="group" aria-label="出卷限制" :aria-describedby="rangeError ? 'assembly-rules-error' : undefined">
            <label>每卷题数<input v-model.number="settings.question_count" class="app-input" aria-label="每卷题数" type="number" :min="settings.purpose === 'training' ? TRAINING_QUESTION_COUNT_MIN : 1" :max="settings.purpose === 'training' ? TRAINING_QUESTION_COUNT_MAX : undefined"></label>
            <label>难度上限<input v-model.number="settings.difficulty_max" class="app-input" aria-label="难度上限" type="number" min="1" max="10"></label>
            <label>同一{{ targetLabel }}最多<input v-model.number="settings.max_questions_per_skill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="settings.question_count"></label>
            <label>解答题最多<input v-model.number="settings.max_written_questions" class="app-input" aria-label="解答题最多" type="number" min="0" :max="settings.question_count"></label>
            <label>近期原题排除次数<input v-model.number="settings.recent_activity_count" class="app-input" aria-label="近期原题排除次数" type="number" min="0"><small>0 = 不排除</small></label>
          </div>
          <p v-if="rangeError" id="assembly-rules-error" class="assembly-rules-error" role="alert">{{ rangeError }}</p>
          <div class="assembly-rule-actions">
            <AppButton variant="ghost" size="small" @click="restoreDefaults">恢复默认</AppButton>
            <AppButton v-if="rulesChanged" variant="ghost" size="small" @click="discardSettingsChanges">放弃修改</AppButton>
            <span v-else-if="settingsMessage && assembly.saveState === 'idle'" role="status">{{ settingsMessage }}</span>
            <span v-else>仅对这张卷生效</span>
          </div>
        </details>
        <div v-if="practiceRules && ruleChecks.length" class="assembly-rules-checks" role="status">
          <strong>需要调整</strong>
          <p v-for="check in ruleChecks" :key="check.label">{{ check.label }}</p>
        </div>

        <section class="assembly-section-editor">
          <header>
            <div>
              <strong>分节</strong>
            </div>
            <AppButton type="button" variant="secondary" size="small" @click="addSection">添加分节</AppButton>
          </header>
          <div v-if="editableSections.length" ref="sectionList" class="assembly-section-list">
            <div v-for="(section,index) in editableSections" :key="section.id">
              <input class="app-input" :value="section.title" :title="section.title" maxlength="80"
                :aria-label="`第 ${index + 1} 节名称`" @change="renameSection(section, $event)">
              <span>{{ section.question_ids.length }} 题</span>
              <AppIconButton size="small" type="button" :label="`删除分节「${section.title}」，保留题目`"
                :icon="X" @click="removeSection(section.id, index, $event)" />
            </div>
          </div>
          <p v-if="sectionError" role="alert" class="assembly-rules-error">{{ sectionError }}</p>
          <p v-if="editableSections.length && assembly.draft.layout_mode !== 'sections'" class="assembly-paper__hint">
            已保留分节。切换到“按手动分节”即可按节出卷。
          </p>
          <p v-else-if="assembly.draft.layout_mode === 'sections'" class="assembly-paper__hint">
            {{ editableSections.length ? '拖动试题或通过“更多操作”移入分节。删除分节会保留题目。' : '添加分节后，可把题目移入对应分节。' }}
          </p>
          <div v-else-if="assembly.draft.layout_mode === 'grouped_by_type'" class="assembly-default-sections">
            <div v-for="section in sheetSections" :key="section.id"><span>{{ section.title }}</span><small>{{ section.questions.length }} 题</small></div>
          </div>
        </section>

      </aside>

      <main class="assembly-paper" aria-labelledby="assembly-preview-title">
        <header class="assembly-paper__heading">
          <div class="assembly-paper__intro">
            <h2 id="assembly-preview-title">卷面预览</h2>
            <span v-if="assembly.selectedQuestionCount" class="assembly-paper__count">
              {{ assembly.selectedQuestionCount }} 题<template v-if="!isTraining"> · {{ assembly.draft.include_answer ? '导出含答案' : '导出不含答案' }}</template>
            </span>
          </div>
          <FeedbackBanner v-if="assembly.message && !recordsOpen && (assembly.saveState !== 'idle' || assembly.recordsState !== 'error')"
            tone="error" :description="assembly.message" />
          <div class="assembly-paper__actions">
            <template v-if="isTraining">
              <AppButton
                v-if="assembly.trainingDraftId"
                variant="secondary"
                size="small"
                :as="RouterLink"
                :to="{ path: '/training', query: { mode: 'paper', draft: assembly.trainingDraftId } }"
              >继续这张训练卷</AppButton>
              <AppButton
                variant="primary"
                size="small"
                :disabled="!assembly.selectedQuestionCount || generating || Boolean(primaryReason)"
                :loading="generating"
                loading-label="正在生成训练卷"
                @click="generate"
              >生成训练卷</AppButton>
            </template>
            <template v-else>
              <AppHelpTooltip label="导出说明">
                <p>预览版本只影响屏幕显示。“导出时包含答案”决定文件是否附答案与解析。</p>
                <p>导出成功后，若草稿未再修改，系统会清空试卷篮。可在导出记录中恢复。</p>
              </AppHelpTooltip>
              <SheetTrigger as-child>
                <AppButton variant="secondary" size="small">
                  <template #leading><History :size="15" aria-hidden="true" /></template>
                  导出记录<span v-if="assembly.records.length" class="assembly-history-count">{{ assembly.records.length }}</span>
                </AppButton>
              </SheetTrigger>
              <div class="assembly-export-controls">
                <TSelect v-select-input v-model="exportFormat" class="app-select assembly-export-format" aria-label="导出格式" :disabled="assembly.submitting">
                  <TOption value="docx" label="Word（方便修改）" />
                  <TOption value="pdf" label="PDF（适合打印）" />
                </TSelect>
                <AppButton
                  variant="primary"
                  size="small"
                  :disabled="!assembly.canExport || assembly.submitting"
                  :loading="assembly.submitting"
                  loading-label="正在提交导出"
                  @click="assembly.submitExport(exportFormat)"
                >
                  <template #leading><Download :size="15" aria-hidden="true" /></template>
                  导出 {{ exportFormat === 'pdf' ? 'PDF' : 'Word' }}
                </AppButton>
              </div>
            </template>
          </div>
        </header>
        <div v-if="isTraining" class="assembly-training-notice">
          <p v-if="primaryReason" class="assembly-rules-note" role="status">{{ primaryReason }}</p>
          <p class="assembly-rules-note">回收批改会调用模型、产生费用，批改前在训练页确认；结果更新这些学生的掌握度，考试分数不受影响。</p>
          <FeedbackBanner v-if="generateMessage" tone="error" :description="generateMessage" />
        </div>
        <div v-else-if="currentJob" class="assembly-job" :class="{ 'is-error': currentJob.status === 'failed' }" role="status">
          <div class="assembly-job__summary">
            <strong>{{ currentJobLabel }}</strong>
            <span v-if="!currentJobDone">{{ Math.round(currentJob.progress * 100) }}%</span>
            <span v-else-if="currentJob.status === 'succeeded' && currentJob.result.draft_cleared === true">可在导出记录中恢复试卷</span>
          </div>
          <progress v-if="!currentJobDone" :value="currentJob.progress" max="1" aria-label="导出进度" />
          <div class="assembly-job__actions">
            <AppButton
              v-if="currentJob.status === 'succeeded' && typeof currentJob.result.download_url === 'string'"
              variant="primary" size="small" :as="'a'" :href="currentJob.result.download_url"
            >下载文件</AppButton>
            <AppButton v-if="!currentJobDone" variant="secondary" size="small"
              :loading="cancellingJob === currentJob.id || currentJob.cancel_requested" loading-label="正在取消"
              @click="cancelExport(currentJob.id)">取消</AppButton>
            <AppButton
              v-if="currentJob.status === 'failed' || currentJob.status === 'cancelled'"
              variant="secondary" size="small" :disabled="assembly.submitting"
              @click="assembly.retryExport(currentJob.id)"
            >重试</AppButton>
          </div>
          <p v-if="currentJob.error" class="assembly-job__error">{{ currentJob.error }}</p>
          <FeedbackBanner v-else-if="!currentJobDone && jobs.syncErrors[currentJob.id]" tone="error"
            :description="jobs.syncErrors[currentJob.id]?.message" action-label="刷新状态" @action="jobs.refresh(currentJob.id)" />
        </div>
        <div ref="paperBody" class="assembly-paper__body">
          <FeedbackBanner v-if="!isTraining && rulesChanged" tone="warning"
            description="出卷设置尚未保存，导出使用上次保存的设置。" />
          <AssemblyPaperSheet variant="page" @pick="emit('pick')" />
        </div>
      </main>
    </div>
  </div>
  <SheetContent class="assembly-history" :aria-describedby="'assembly-history-description'">
    <SheetHeader class="assembly-history__heading">
      <SheetTitle as="h2">导出记录</SheetTitle>
      <SheetDescription id="assembly-history-description">恢复会用当时的试题和设置替换当前草稿。</SheetDescription>
    </SheetHeader>
    <section class="assembly-record-section">
      <header>
        <label v-if="assembly.records.length || recordFilter" class="assembly-history__search">
          <input ref="recordSearch" v-model="recordFilter" type="search" class="app-input"
            placeholder="搜索试卷标题或文件名" aria-label="搜索试卷标题或文件名"
            @keydown.esc="event => { if (recordFilter) { event.preventDefault(); event.stopPropagation(); resetRecordFilter() } }">
        </label>
        <span v-if="assembly.recordsState === 'ready'" role="status">{{ filteredRecords.length }} 条</span>
        <AppButton variant="secondary" size="small" :loading="assembly.recordsState === 'loading'"
          :disabled="Boolean(recordAction)" loading-label="正在刷新" @click="refreshRecords">
          <template #leading><RotateCw :size="15" aria-hidden="true" /></template>刷新
        </AppButton>
        <FeedbackBanner v-if="assembly.message && assembly.recordsState !== 'error'" tone="error" :description="assembly.message" />
        <FeedbackBanner v-else-if="recordNotice" tone="success" :description="recordNotice" />
      </header>
      <StatePanel v-if="assembly.recordsState === 'loading'" kind="loading" title="正在读取导出记录…" compact />
      <StatePanel v-else-if="assembly.recordsState === 'error'" kind="error" title="导出记录暂时无法读取。" compact retry-label="重新读取" @retry="refreshRecords" />
      <ul v-else-if="filteredRecords.length" class="assembly-records">
        <li v-for="record in filteredRecords" :key="record.id">
          <div>
            <strong>{{ record.title || '未命名试卷' }}</strong>
            <span v-if="record.source === 'ai'" class="assembly-record-source">AI 组卷</span>
            <span>
              <template v-if="recordDate(record.created_at)">{{ recordDate(record.created_at) }} · </template>{{ record.question_count }} 题 ·
              {{ record.export_format === 'docx' ? 'Word' : record.export_format.toUpperCase() }} ·
              {{ record.include_answer ? '含答案' : '不含答案' }}
            </span>
            <small>{{ record.filename }}</small>
          </div>
          <div>
            <AppButton :as="'a'" variant="secondary" size="small" :href="record.download_url">下载</AppButton>
            <AppButton variant="secondary" size="small" :disabled="Boolean(recordAction) || assembly.saveState === 'saving'"
              :loading="recordAction?.id === record.id && recordAction.type === 'restore'" loading-label="正在恢复"
              @click="restoreRecord(record.id)">恢复</AppButton>
            <AppButton class="is-danger" variant="ghost" size="small" :disabled="Boolean(recordAction)"
              :loading="recordAction?.id === record.id && recordAction.type === 'delete'" loading-label="正在删除"
              @click="deleteRecord(record)">删除</AppButton>
          </div>
        </li>
      </ul>
      <StatePanel v-else-if="assembly.records.length" kind="empty" title="没有匹配的导出记录" compact>
        <template #actions><AppButton size="small" @click="resetRecordFilter">清空搜索</AppButton></template>
      </StatePanel>
      <StatePanel v-else kind="empty" title="还没有导出记录" description="导出 Word 或 PDF 后，可在这里下载文件或恢复试卷。" compact />
    </section>
  </SheetContent>
  </Sheet>
</template>

<style scoped>
.assembly-rules {
  border-top: 1px solid var(--color-border-subtle);
  padding: var(--space-2) var(--space-4);
}

.assembly-rules > summary {
  cursor: pointer;
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-semibold);
  display: flex;
  flex-wrap: wrap;
  gap: 2px 8px;
  align-items: center;
}

.assembly-rules:not([open]) > summary svg { transform: rotate(-90deg); }

.assembly-rules > summary small {
  flex-basis: 100%;
  color: var(--color-text-muted);
  font-weight: var(--font-weight-normal);
  font-size: var(--font-size-caption);
}

.assembly-rules-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 10px;
  margin-top: 8px;
  font-size: var(--font-size-caption);
  color: var(--color-text-secondary);
}

.assembly-purpose { padding: 10px 14px 0; display: grid; gap: 4px; }
.assembly-purpose__caption { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.assembly-purpose__segmented { display: flex; width: 100%; }
.assembly-purpose__segmented > * { flex: 1; }

.assembly-rules-grid label { display: grid; align-content: start; gap: 3px; min-width: 0; }
.assembly-rules-grid input { width: 100%; min-width: 0; }

.assembly-rules-grid small { color: var(--color-text-muted); }

.assembly-rules-note {
  font-size: var(--font-size-caption);
  color: var(--color-text-muted);
  margin: 6px 0 0;
}

.assembly-rule-actions {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2);
  color: var(--color-text-secondary); font-size: var(--font-size-caption);
}

.assembly-rules-checks {
  padding: var(--space-2) var(--space-4);
  background: var(--color-warning-subtle);
  color: var(--color-warning);
  font-size: var(--font-size-caption);
}
.assembly-rules-checks p { margin: 0; }
.assembly-rules-error { margin-block: var(--space-1); color: var(--color-danger); font-size: var(--font-size-caption); }

.assembly-badge {
  background: var(--color-warning-subtle);
  color: var(--color-warning);
  border-radius: var(--radius-tag);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-normal);
  padding: 1px 6px;
}

</style>
