<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import { isAmbiguousWriteError } from '../../api/errors'
import AppButton from '@/components/design-system/AppButton.vue'

import { computed, onBeforeUnmount, onMounted, ref, toRef } from 'vue'
import { Files, FolderOpen, CircleCheck, Copy, FileWarning } from '@lucide/vue'
import { usePaperImport } from '../../stores/paper-import'

import {
  questionBankApi,
  analysisIntakeCostNote, analysisRequestPlan,
  questionJobFailures,
  questionJobFailuresCsv,
  questionJobRetryIds,
  type CurriculumVolume,
} from '../../api/question-bank'
import { chapterTypeJobSummary, TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import QuestionPreviewDialog from '../training/QuestionPreviewDialog.vue'
import { CURRICULUM_SCOPE_STORAGE_KEY } from '../../stores/curriculum-scope'
import { useJobStore } from '../../stores/jobs'
import { useConfirm } from '../../composables/useConfirm'
import { useQuestionBankStore } from '../../stores/question-bank'
import { questionImportOutcome, taskOutcome } from '../shell/task-center-format'

const bank = useQuestionBankStore()
const jobStore = useJobStore()
const { confirm } = useConfirm()
const busy = ref(false)
const feedback = ref('')
const queueWarning = ref(false)
const emit = defineEmits<{ proof: [id: number], close: [] }>()
const batch = usePaperImport()
const summary = computed(() => batch.totals)
const firstIssue = computed(() => batch.results.find(item => item.issues > 0))
let announceNewJobs = false

// 导入时可指定教材册别，用来补齐文件名推断不出的年级/学期/教材版本。
const volumeOptions = ref<CurriculumVolume[]>([])
const importVolumeId = toRef(batch, 'volume')
const volumeState = ref<'loading' | 'ready' | 'error'>('loading')

onMounted(() => {
  batch.visible = true
  void jobStore.refreshTracked(reference => ['question_import', 'tagging_sync', 'question_bank_sync', 'chapter_type_organize', 'question_bank_repair'].includes(reference.jobType))
  void loadVolumes()
})
async function loadVolumes() {
  volumeState.value = 'loading'
  try {
    const catalog = await questionBankApi.getCurriculum(undefined, false)
    volumeOptions.value = catalog.volumes
    volumeState.value = 'ready'
    const remembered = globalThis.localStorage
      ?.getItem(CURRICULUM_SCOPE_STORAGE_KEY)
      ?.trim()
    if (!batch.rows.length && remembered && catalog.volumes.some((volume) => volume.id === remembered)) {
      importVolumeId.value = remembered
    }
  } catch {
    if (!volumeOptions.value.length) volumeState.value = 'error'
  }
}

const jobs = computed(() => {
  const all = Object.values(jobStore.jobs)
  const parents = all.filter(job => job.job_type === 'question_import' || job.job_type === 'tagging_sync'
    || (job.job_type === 'question_bank_repair' && (job.status === 'failed' || job.status === 'cancelled'
      || job.result.outcome === 'partial'))
    || (job.job_type === 'question_bank_sync' && (Number.isSafeInteger(job.result.chapter_type_job_id) || typeof job.result.chapter_type_state === 'string')))
  const attached = new Set(parents.map(job => job.result.chapter_type_job_id))
  return [...parents, ...all.filter(job => job.job_type === 'chapter_type_organize' && !attached.has(job.id))].sort((left, right) => right.id - left.id)
})
const hasRunningJobs = computed(() => batch.running || jobs.value.some(job => !TERMINAL_JOB_STATUSES.has(job.status)))
defineExpose({ hasRunningJobs })
onBeforeUnmount(() => {
  batch.visible = false
  announceNewJobs = true
  for (const job of jobs.value) if (!TERMINAL_JOB_STATUSES.has(job.status)) jobStore.announce(job.id)
})
const jobTypeLabels: Record<string, string> = { question_import: '试卷导入', tagging_sync: 'AI 标注', question_bank_sync: '考试题目入库', chapter_type_organize: '章节题型整理', question_bank_repair: '补齐题库资料' }

const statusLabels: Record<string, string> = {
  queued: '等待中',
  running: '进行中',
  paused: '已暂停',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

function safeCount(result: Record<string, unknown>, key: string): number {
  const value = result[key]
  return Number.isSafeInteger(value) && Number(value) >= 0 ? Number(value) : 0
}

interface ImportMatchEntry {
  questionNumber: string
  matchedQuestionId: number
  matchedPaperTitle: string
  matchedQuestionNumber: string
  questionId: number | null
  matchKind: string
  reason: string
}

function toMatchEntry(item: Record<string, unknown>): ImportMatchEntry {
  const matchedId = Number(item.matched_question_id)
  const newId = Number(item.question_id)
  return {
    questionNumber: typeof item.question_number === 'string' ? item.question_number : '',
    matchedQuestionId: Number.isSafeInteger(matchedId) ? matchedId : 0,
    matchedPaperTitle: typeof item.matched_paper_title === 'string' ? item.matched_paper_title : '',
    matchedQuestionNumber: typeof item.matched_question_number === 'string' ? item.matched_question_number : '',
    questionId: Number.isSafeInteger(newId) && newId > 0 ? newId : null,
    matchKind: typeof item.match_kind === 'string' ? item.match_kind : 'suspected',
    reason: typeof item.reason === 'string' ? item.reason : '',
  }
}

function recordList(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter((item): item is Record<string, unknown> => typeof item === 'object' && item !== null)
    : []
}

function exactDuplicates(result: Record<string, unknown>): ImportMatchEntry[] {
  return recordList(result.exact_duplicates).map((item) => ({
    ...toMatchEntry(item),
    matchKind: 'exact',
  }))
}

function nearDuplicateHints(result: Record<string, unknown>): ImportMatchEntry[] {
  return recordList(result.near_duplicate_hints).map(toMatchEntry)
}

function similarHints(result: Record<string, unknown>): ImportMatchEntry[] {
  return nearDuplicateHints(result).filter((hint) => hint.matchKind !== 'answer_conflict')
}

function conflictHints(result: Record<string, unknown>): ImportMatchEntry[] {
  return nearDuplicateHints(result).filter((hint) => hint.matchKind === 'answer_conflict')
}

interface DuplicatePaper {
  paperId: number
  title: string
}

function duplicatePapers(result: Record<string, unknown>): DuplicatePaper[] {
  return recordList(result.duplicate_papers).map((item) => ({
    paperId: Number.isSafeInteger(Number(item.paper_id)) ? Number(item.paper_id) : 0,
    title: typeof item.title === 'string' ? item.title : '',
  })).filter((item) => item.paperId > 0)
}

function importDetailSummary(result: Record<string, unknown>): string {
  const parts: string[] = []
  const exact = exactDuplicates(result).length
  const similar = similarHints(result).length
  const conflicts = conflictHints(result).length
  if (exact > 0) parts.push(`完全相同已关联 ${exact}`)
  if (similar > 0) parts.push(`相似或变式 ${similar}`)
  if (conflicts > 0) parts.push(`答案不同 ${conflicts}`)
  return parts.length ? parts.join(' · ') : '查看导入明细'
}

function importFileCounts(file: Record<string, unknown>): string {
  const questions = safeCount(file, 'question_count')
  return questions > 0
    ? `${questions} 题 · 已对应答案 ${safeCount(file, 'answer_match_count')} 题`
    : ''
}

function importReviewReasons(file: Record<string, unknown>): string[] {
  return Array.isArray(file.review_reasons)
    ? file.review_reasons.filter((reason): reason is string => typeof reason === 'string')
    : []
}

const previewQuestionId = ref<number | null>(null)
const previewTitle = ref('')

function openPreview(questionId: number, title: string): void {
  previewTitle.value = title
  previewQuestionId.value = questionId
}

function closePreview(): void {
  previewQuestionId.value = null
}

function matchedLabel(entry: ImportMatchEntry): string {
  const paper = entry.matchedPaperTitle ? `《${entry.matchedPaperTitle}》` : '题库已有题目'
  return entry.matchedQuestionNumber ? `${paper}第 ${entry.matchedQuestionNumber} 题` : paper
}

function jobCompletionNote(job: JobResponse): string {
  if (job.payload.recover_of_job_id) return job.detail || '本地恢复已有返回，不调用模型；关联完整度另见待处理清单。'
  if (!TERMINAL_JOB_STATUSES.has(job.status)) return job.detail || job.stage || '任务等待服务处理'
  if (job.job_type === 'question_import') return questionImportOutcome(job).note
  if (job.job_type === 'question_bank_repair') return taskOutcome(job).note || job.detail
  if (job.status === 'failed') return '标签或判定点没有完成；已保存结果不会撤销。'
  if (job.status === 'cancelled') return '任务已取消；已保存结果不会撤销。'
  if (Array.isArray(job.result.not_sent_question_ids) && job.result.not_sent_question_ids.length > 0) return taskOutcome(job).note
  const reviewCount = safeCount(job.result, 'criteria_needs_review_count')
  if (reviewCount > 0) return `${reviewCount} 道题的判定点需要审核，本任务不计为分析成功。`
  if (job.result.outcome === 'complete') return '基础分析已保存。完整状态见“处理结果”，明确无匹配的分类不算失败。'
  if (job.result.outcome === 'partial') return '已有分析已保存，仍有资料需处理；具体原因见“处理结果”。'
  return '分析任务已结束，请核对各项结果。'
}

function chooseFiles(event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  const files = [...(input.files ?? [])]
  input.value = ''
  feedback.value = ''
  void batch.scan(files)
}

async function startTagging(): Promise<void> {
  queueWarning.value = false
  const ids = [...bank.selectedQuestionIds]
  const count = ids.length
  if (count === 0 || busy.value) return
  busy.value = true
  feedback.value = ''
  let submitting = false
  try {
    const selected = new Set(ids)
    const selectedItems = bank.questions.filter((item) => selected.has(item.id))
    const volumeIds = [...new Set(selectedItems.map((item) => (
      bank.papers.find((paper) => paper.id === item.paper_id)?.curriculum_volume_id ?? ''
    )).filter(Boolean))]
    if (selectedItems.length !== count || volumeIds.length !== 1) {
      queueWarning.value = true
      feedback.value = '请选择同一份且教材资料完整的试卷题目，或在左侧勾选试卷后，从“批量操作”选择“补齐缺失分析”。'
      return
    }
    const volumeId = volumeIds[0]
    if (!volumeId) return
    const preview = await questionBankApi.previewTagging(ids, volumeId)
    if (!await confirm({ title: '启动 AI 标注？',
      message: `将对已选 ${count} 道题分析入库。${analysisIntakeCostNote(analysisRequestPlan(count, count, preview.link_plan?.request_limit))}`, confirmLabel: '启动' })) return
    submitting = true
    const job = await questionBankApi.submitTagging(
      ids, volumeId, undefined, undefined, false, undefined,
      undefined,
      { ...(preview.link_plan ?? { question_count: count, request_limit: 2 * Math.ceil(count / 8) }),
        completion_version: 1, classification_request_limit: count, confirmed: true },
    )
    jobStore.track(job, { announce: announceNewJobs })
    feedback.value = `已提交 ${count} 道题的 AI 标注任务。`
  } catch (error) {
    queueWarning.value = true
    feedback.value = submitting && isAmbiguousWriteError(error)
      ? 'AI 标注任务提交结果待核对，请先查看任务记录，避免重复计费。'
      : 'AI 标注任务没有提交，当前选择保持不变。'
  } finally {
    busy.value = false
  }
}

async function retry(job: JobResponse): Promise<void> {
  if (busy.value) return
  queueWarning.value = false
  if (job.job_type === 'tagging_sync') {
    const ids = questionJobRetryIds(job)
    if (ids.length === 0) {
      feedback.value = '服务端没有提供可安全重试的题目范围，请先刷新任务。'
      return
    }
    const confirmed = await confirm({
      title: '重试失败题目？',
      message: `只重新分析 ${ids.length} 道失败题目。${analysisIntakeCostNote(analysisRequestPlan(ids.length, ids.length))}已发送的失败项重新分析可能再次收费。`,
      confirmLabel: '重试',
    })
    if (!confirmed) return
    busy.value = true
    try {
      jobStore.track(await questionBankApi.retryTagging(job.id, ids, undefined,
        { question_count: ids.length, request_limit: 2 * Math.ceil(ids.length / 8),
          completion_version: 1, classification_request_limit: ids.length, confirmed: true }), { announce: announceNewJobs })
      feedback.value = '失败题目已提交新的重试任务。'
    } catch (error) {
      queueWarning.value = true
      feedback.value = isAmbiguousWriteError(error)
        ? '重试结果待核对，请先查看任务记录，避免重复计费。'
        : '重试任务没有提交，原任务记录保持不变。'
    } finally {
      busy.value = false
    }
    return
  }

  busy.value = true
  try {
    jobStore.track(await questionBankApi.retryImport(job.id), { announce: announceNewJobs })
    feedback.value = '导入重试已经提交。'
  } catch (error) {
    queueWarning.value = true
    feedback.value = isAmbiguousWriteError(error)
      ? '导入重试结果待核对，请先查看任务记录。'
      : '导入重试没有提交，原任务记录保持不变。'
  } finally {
    busy.value = false
  }
}

async function recover(job: JobResponse): Promise<void> {
  if (busy.value) return
  queueWarning.value = false
  busy.value = true
  feedback.value = ''
  try {
    jobStore.track(await questionBankApi.recoverTagging(job.id), { announce: announceNewJobs })
    feedback.value = '本地恢复已提交：只接收原任务已保存的返回并补缺项，模型请求为 0 次。缺少原返回时会停住。'
  } catch (error) {
    queueWarning.value = true
    feedback.value = isAmbiguousWriteError(error)
      ? '本地恢复结果待核对，请刷新原任务。没有追加模型请求。'
      : '本地恢复未能提交，请刷新原任务后查看；没有追加模型请求。'
  } finally {
    busy.value = false
  }
}

function downloadFailures(job: JobResponse): void {
  const csv = `\uFEFF${questionJobFailuresCsv(job.result)}`
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `题库任务-${job.id}-失败清单.csv`
  link.click()
  URL.revokeObjectURL(url)
}
</script>

<template>
  <section class="qb-jobs" aria-label="上传试卷与任务">
    <p v-if="volumeState === 'loading'" role="status">正在读取教材册别…</p>
    <FeedbackBanner v-else-if="volumeState === 'error'" tone="warning" description="教材册别暂时无法读取。继续上传将按文件名推断册别。" action-label="重试" @action="loadVolumes" />
    <label v-else-if="volumeOptions.length" class="qb-volume-picker">
      <span>教材册别</span>
      <TSelect v-select-input class="app-select" v-model="importVolumeId" :disabled="busy || batch.running || batch.started" aria-label="选择导入试卷的教材册别">
        <TOption value="" label="不指定（仅按文件名推断）" />
        <TOption v-for="volume in volumeOptions" :key="volume.id" :value="volume.id" :label="(volume.label)" />
      </TSelect>
      
    </label>

    <div v-if="!batch.started" class="paper-pickers">
      <label class="qb-file-picker">
        <input type="file" webkitdirectory multiple :disabled="busy || batch.running || volumeState === 'loading'" @change="chooseFiles">
        <FolderOpen :size="23" aria-hidden="true" />
        <span><strong>选择整个文件夹</strong><small>含子文件夹，自动跳过重复文件</small></span>
      </label>
      <label class="qb-file-picker">
        <input type="file" accept=".docx,.pdf" multiple :disabled="busy || batch.running || volumeState === 'loading'" @change="chooseFiles">
        <Files :size="23" aria-hidden="true" />
        <span>
          <strong>选择 Word / PDF</strong>
          <small>可多选 .docx 和 .pdf，每份不超过 200 MB</small>
        </span>
      </label>
      <AppButton v-if="bank.selectedCount" variant="secondary"
        type="button"
        :disabled="busy"
        @click="startTagging"
      >
        AI 标注已选 {{ bank.selectedCount }} 题
      </AppButton>
    </div>
    <FeedbackBanner v-if="feedback" :tone="queueWarning ? 'warning' : 'info'" :description="feedback" />

    <section v-if="batch.rows.length || batch.ignored" class="import-summary" aria-label="本次文件队列">
      <header aria-live="polite">
        <strong v-if="batch.scanning">正在检查重复文件…</strong>
        <strong v-else-if="batch.started">{{ batch.running ? '正在导入' : '导入结束' }} · 已入库 {{ summary.saved }} 份，共 {{ summary.questions }} 题</strong>
        <strong v-else>找到 {{ batch.rows.length }} 份试卷 · 可导入 {{ batch.ready }} 份</strong>
        <span v-if="summary.skipped > summary.auxiliary">跳过重复 {{ summary.skipped - summary.auxiliary }} 份</span>
        <span v-if="summary.auxiliary">辅助文件 {{ summary.auxiliary }} 份</span>
        <span v-if="summary.errors" class="warn">{{ summary.errors }} 份未完成</span>
        <span v-if="batch.ignored">忽略其他文件 {{ batch.ignored }} 个</span>
      </header>
      <progress v-if="batch.started && batch.running" :max="batch.rows.length" :value="summary.saved + summary.skipped + summary.errors" />
      <ul>
        <li v-for="item in batch.results" :key="item.index">
          <CircleCheck v-if="item.imported" :size="16" class="ok" />
          <Copy v-else-if="item.skipped" :size="16" />
          <FileWarning v-else-if="item.failed" :size="16" class="warn" />
          <Files v-else :size="16" />
          <span class="filename" :title="item.name">{{ item.name }}</span>
          <small v-if="item.note">{{ item.note }}</small>
          <span :class="{ ok: item.imported, warn: item.failed }">{{ item.label }}{{ item.imported ? ' · ' + item.questions + ' 题' : '' }}</span>
          <AppButton v-if="item.auxiliary && !batch.running" size="small" variant="ghost" @click="batch.importAsPaper(item.index)">按试卷导入</AppButton>
          <AppButton v-if="item.paper" variant="ghost" size="small" @click="emit('proof', item.paper)">
            {{ item.issues ? item.issues + ' 处疑点' : '原卷对照' }}
          </AppButton>
        </li>
      </ul>
      <p v-if="!batch.started">解析成功后自动入库。有疑点的题目可以稍后校对。</p>
      <p v-else-if="summary.issues">本次导入发现 {{ summary.issues }} 处疑点，试卷已经入库。</p>
      <footer>
        <AppButton v-if="!batch.started" variant="primary" :disabled="batch.running || !batch.ready" @click="batch.start()">开始导入（{{ batch.ready }}）</AppButton>
        <template v-else>
          <AppButton v-if="summary.retry && !batch.running" @click="batch.start(true)">重试 {{ summary.retry }} 份</AppButton>
          <AppButton v-if="firstIssue" @click="emit('proof', firstIssue.paper)">核对疑点（{{ summary.issues }}）</AppButton>
          <AppButton v-if="!batch.running" variant="ghost" @click="batch.reset()">继续导入</AppButton>
          <AppButton v-if="!batch.running" variant="primary" @click="emit('close')">返回试卷库</AppButton>
        </template>
      </footer>
    </section>
    <p v-else>文件按内容去重。解析成功后自动入库，可随时对照原卷修改。</p>

    <details v-if="jobs.length" class="qb-job-history">
      <summary>查看任务记录（{{ jobs.length }}）</summary>
      <div class="qb-job-list">
        <article v-for="job in jobs" :key="job.id" class="qb-job">
          <header>
            <div>
              <strong>{{ job.payload.recover_of_job_id ? '本地恢复' : jobTypeLabels[job.job_type] }} #{{ job.id }}</strong>
              <span>{{ job.job_type === 'question_import' && TERMINAL_JOB_STATUSES.has(job.status)
                ? questionImportOutcome(job).label
                : job.job_type === 'question_bank_repair' ? taskOutcome(job).label
                : statusLabels[job.status] || job.status }} · {{ Math.round(job.progress * 100) }}%</span>
            </div>
            <progress :value="job.progress" max="1">{{ Math.round(job.progress * 100) }}%</progress>
          </header>
          <p v-if="job.job_type !== 'chapter_type_organize'">{{ jobCompletionNote(job) }}</p>
          <template v-for="summary in [chapterTypeJobSummary(job, jobStore.jobs)]" :key="summary?.note ?? job.id">
            <details v-if="summary?.chapters.length" class="qb-import-detail">
              <summary>{{ summary.note }}</summary>
              <div v-for="chapter in summary.chapters" :key="chapter.label" class="qb-import-detail__group">
                <p>{{ chapter.label }}<span v-if="chapter.newTypeCount"> · 新增 {{ chapter.newTypeCount }} 类</span><span v-if="chapter.questionCount"> · 处理 {{ chapter.questionCount }} 题</span></p>
                <p v-for="type in chapter.types" :key="type.name">{{ type.name }} · {{ type.questionCount }} 题</p>
              </div>
            </details>
            <p v-else-if="summary" role="status">{{ summary.note }}</p>
          </template>
          <template v-if="job.job_type === 'question_import' && TERMINAL_JOB_STATUSES.has(job.status)">
            <div v-for="(file, index) in recordList(job.result.files)" :key="index">
              <strong v-if="typeof file.filename === 'string'">{{ file.filename }}</strong>
              <p v-if="importFileCounts(file)">{{ importFileCounts(file) }}</p>
              <AppButton v-if="Number(file.paper_id) > 0" variant="ghost" size="small" @click="emit('proof', Number(file.paper_id))">原卷对照</AppButton>
              <p v-for="(reason, reasonIndex) in importReviewReasons(file)" :key="reasonIndex">{{ reason }}</p>
            </div>
            <FeedbackBanner v-for="dup in duplicatePapers(job.result)" :key="`dup-${dup.paperId}`" tone="warning">
              这份试卷已在题库中（《{{ dup.title }}》），本次未重复入库。
            </FeedbackBanner>
            <details
              v-if="exactDuplicates(job.result).length || nearDuplicateHints(job.result).length"
              class="qb-import-detail"
            >
              <summary>{{ importDetailSummary(job.result) }}</summary>
              <div class="qb-import-detail__groups">
                <section v-if="exactDuplicates(job.result).length" class="qb-import-detail__group">
                  <h4>完全相同，已关联</h4>
                  <ul>
                    <li v-for="(entry, index) in exactDuplicates(job.result)" :key="`exact-${index}`">
                      <span>本卷第 {{ entry.questionNumber }} 题 ↔ {{ matchedLabel(entry) }}</span>
                      <AppButton
                        type="button"
                       
                        variant="ghost" size="small" @click="openPreview(entry.matchedQuestionId, matchedLabel(entry))"
                      >查看</AppButton>
                    </li>
                  </ul>
                </section>
                <section v-if="similarHints(job.result).length" class="qb-import-detail__group">
                  <h4>相似或变式，供核对</h4>
                  <ul>
                    <li v-for="(entry, index) in similarHints(job.result)" :key="`similar-${index}`">
                      <span>本卷第 {{ entry.questionNumber }} 题 ↔ {{ matchedLabel(entry) }}</span>
                      <small v-if="entry.reason">{{ entry.reason }}</small>
                      <AppButton
                        type="button"
                       
                        variant="ghost" size="small" @click="openPreview(entry.matchedQuestionId, matchedLabel(entry))"
                      >查看</AppButton>
                      <AppButton
                        v-if="entry.questionId !== null"
                        type="button"
                       
                        variant="ghost" size="small" @click="openPreview(entry.questionId, `本卷第 ${entry.questionNumber} 题`)"
                      >查看新题</AppButton>
                    </li>
                  </ul>
                </section>
                <section v-if="conflictHints(job.result).length" class="qb-import-detail__group is-danger">
                  <h4>同题答案不同</h4>
                  <p class="qb-import-detail__note">已分别入库，可对照原卷查看。</p>
                  <ul>
                    <li v-for="(entry, index) in conflictHints(job.result)" :key="`conflict-${index}`">
                      <span>本卷第 {{ entry.questionNumber }} 题 ↔ {{ matchedLabel(entry) }}</span>
                      <small v-if="entry.reason">{{ entry.reason }}</small>
                      <AppButton
                        type="button"
                       
                        variant="ghost" size="small" @click="openPreview(entry.matchedQuestionId, matchedLabel(entry))"
                      >查看</AppButton>
                      <AppButton
                        v-if="entry.questionId !== null"
                        type="button"
                       
                        variant="ghost" size="small" @click="openPreview(entry.questionId, `本卷第 ${entry.questionNumber} 题`)"
                      >查看新题</AppButton>
                    </li>
                  </ul>
                </section>
              </div>
            </details>
          </template>
          <div class="app-notice-group">
            <FeedbackBanner v-if="job.payload.recover_of_job_id" tone="info">
              本地恢复：本次补写结果 {{ safeCount(job.result, 'recovered_count') }} 道，
              仍无法恢复 {{ Array.isArray(job.result.failed_question_ids) ? job.result.failed_question_ids.length : 0 }} 道；模型请求 0 次。关联是否齐全另见待处理清单。
            </FeedbackBanner>
            <FeedbackBanner v-else-if="!['question_import', 'question_bank_repair'].includes(job.job_type) && job.result.outcome === 'partial'" tone="warning">
              部分完成：成功
              {{ safeCount(job.result, 'tagged_count') || safeCount(job.result, 'question_count') }}，
              跳过 {{ safeCount(job.result, 'skipped_complete_count') }}，
              失败 {{ safeCount(job.result, 'failed_count') }}。
            </FeedbackBanner>
            <FeedbackBanner v-if="safeCount(job.result, 'criteria_needs_review_count') > 0" tone="warning">
              待审核判定点 {{ safeCount(job.result, 'criteria_needs_review_count') }} 道；
              审核通过前不会显示为成功。
            </FeedbackBanner>
            <FeedbackBanner v-if="job.job_type === 'question_import' && job.result.restore_required === true" tone="warning" description="这是旧版删除流程留下的任务记录。无需恢复旧试卷；重新上传时会按当前流程全新入库。" />
            <FeedbackBanner v-if="job.error && !(job.job_type === 'question_import' && job.error === 'question import request is unavailable')" tone="error" :description="job.error" />
          </div>
          <details v-if="job.payload.recover_of_job_id && questionJobFailures(job.result).length">
            <summary>尚未恢复的原因</summary>
            <ul><li v-for="failure in questionJobFailures(job.result)" :key="failure.question_id">
              题目 #{{ failure.question_id }}：{{ failure.message }}
              <AppButton variant="ghost" size="small" @click="openPreview(failure.question_id, '恢复待核对题目')">查看题目</AppButton>
            </li></ul>
          </details>
          <FeedbackBanner v-if="jobStore.syncErrors[job.id]" role="alert" tone="error"
            :description="jobStore.syncErrors[job.id]?.message + (jobStore.syncErrors[job.id]?.requestId ? ` 请求编号：${jobStore.syncErrors[job.id]?.requestId}` : '')" />
          <div class="qb-job__actions">
            <AppButton
              v-if="!TERMINAL_JOB_STATUSES.has(job.status)"
              type="button"
             
              variant="ghost" size="small" @click="jobStore.cancel(job.id)"
            >
              请求取消
            </AppButton>
            <AppButton type="button" variant="secondary" size="small" @click="jobStore.refresh(job.id)">刷新</AppButton>
            <AppButton v-if="['tagging_sync', 'question_bank_repair'].includes(job.job_type) && TERMINAL_JOB_STATUSES.has(job.status)"
              type="button" variant="secondary" size="small" :disabled="busy" @click="recover(job)">
              本地恢复已有结果 · 不调用模型
            </AppButton>
            <AppButton
              v-if="questionJobFailures(job.result).length"
              type="button"
             
              variant="secondary" size="small" @click="downloadFailures(job)"
            >
              下载失败清单
            </AppButton>
            <AppButton
              v-if="
                TERMINAL_JOB_STATUSES.has(job.status) &&
                (job.job_type === 'question_import'
                  ? job.result.restore_required !== true && (
                    job.status === 'cancelled' || job.result.retryable === true ||
                    (job.status === 'failed' && job.error !== 'question import request is unavailable'))
                  : questionJobRetryIds(job).length > 0 &&
                    (job.status !== 'succeeded' || job.result.outcome === 'partial'))
              "
              type="button"
             
              :disabled="busy"
              variant="secondary" size="small" @click="retry(job)"
            >
               {{ job.job_type === 'tagging_sync' ? '重新分析失败项 · 可能收费' : '重试允许的失败项' }}
            </AppButton>
          </div>
        </article>
      </div>
    </details>
    <QuestionPreviewDialog
      :question-id="previewQuestionId"
      :title="previewTitle"
      @close="closePreview"
    />
  </section>
</template>

<style scoped>
.paper-pickers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.paper-pickers label { gap: 14px; min-height: 86px; padding: 16px; color: var(--color-accent); }
.import-summary { display: grid; gap: 12px; font-size: var(--font-size-dense); }
.import-summary header, .import-summary footer, .import-summary li { display: flex; align-items: center; gap: 12px; }
.import-summary footer { justify-content: flex-end; }
.import-summary progress { width: 100%; accent-color: var(--color-accent); height: 6px; }
.import-summary ul { max-height: 33vh; overflow: auto; list-style: none; margin: 0; padding: 0; border: 1px solid var(--color-border); border-radius: 10px; }
.import-summary li { min-height: 44px; padding: 6px 12px; color: var(--color-text-muted); }
.import-summary li + li { border-top: 1px solid var(--color-border); }
.filename { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; color: var(--color-text); }
.import-summary .ok { color: var(--color-success, #147759); }
.import-summary .warn { color: var(--color-warning, #995500); }
.qb-jobs p { margin: 0; color: var(--color-text-secondary); }
</style>
