<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import { isAmbiguousWriteError } from '../../api/errors'
import AppButton from '@/components/design-system/AppButton.vue'

import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  questionBankApi,
  chapterTypeCostNote,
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

const props = withDefaults(defineProps<{
  pendingTaxonomyCount?: number
  pendingTaxonomyState?: 'idle' | 'loading' | 'ready' | 'empty' | 'error'
}>(), {
  pendingTaxonomyCount: 0,
  pendingTaxonomyState: 'ready',
})

const pendingTaxonomyLabel = computed(() => {
  if (props.pendingTaxonomyState === 'idle' || props.pendingTaxonomyState === 'loading') return '读取中'
  if (props.pendingTaxonomyState === 'error') return '读取失败'
  return String(props.pendingTaxonomyCount)
})

const emit = defineEmits<{
  reviewTaxonomy: []
}>()

const bank = useQuestionBankStore()
const jobStore = useJobStore()
const { confirm } = useConfirm()
const busy = ref(false)
const feedback = ref('')
const queueWarning = ref(false)
const queuedFiles = ref<Array<{ name: string; state: string; failed?: boolean }>>([])
let announceNewJobs = false

// 导入时可指定教材册别，用来补齐文件名推断不出的年级/学期/教材版本。
const volumeOptions = ref<CurriculumVolume[]>([])
const importVolumeId = ref('')
const volumeState = ref<'loading' | 'ready' | 'error'>('loading')

onMounted(() => {
  void jobStore.refreshTracked(reference => ['question_import', 'tagging_sync', 'question_bank_sync', 'chapter_type_organize'].includes(reference.jobType))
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
    if (remembered && catalog.volumes.some((volume) => volume.id === remembered)) {
      importVolumeId.value = remembered
    }
  } catch {
    if (!volumeOptions.value.length) volumeState.value = 'error'
  }
}

const jobs = computed(() => {
  const all = Object.values(jobStore.jobs)
  const parents = all.filter(job => job.job_type === 'question_import' || job.job_type === 'tagging_sync'
    || (job.job_type === 'question_bank_sync' && (Number.isSafeInteger(job.result.chapter_type_job_id) || typeof job.result.chapter_type_state === 'string')))
  const attached = new Set(parents.map(job => job.result.chapter_type_job_id))
  return [...parents, ...all.filter(job => job.job_type === 'chapter_type_organize' && !attached.has(job.id))].sort((left, right) => right.id - left.id)
})
const hasRunningJobs = computed(() => jobs.value.some(job => !TERMINAL_JOB_STATUSES.has(job.status)))
defineExpose({ hasRunningJobs })
onBeforeUnmount(() => {
  announceNewJobs = true
  for (const job of jobs.value) if (!TERMINAL_JOB_STATUSES.has(job.status)) jobStore.announce(job.id)
})
const jobTypeLabels: Record<string, string> = { question_import: '试卷导入', tagging_sync: 'AI 标注', question_bank_sync: '考试题目入库', chapter_type_organize: '章节题型整理' }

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
    ? `${questions} 题 · 已对应答案 ${safeCount(file, 'answer_match_count')} 题 · 待核对 ${safeCount(file, 'questions_needing_review')} 题`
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
  if (job.status === 'failed') return '标签或判定点没有完成；已保存结果不会撤销。'
  if (job.status === 'cancelled') return '任务已取消；已保存结果不会撤销。'
  if (Array.isArray(job.result.not_sent_question_ids) && job.result.not_sent_question_ids.length > 0) return taskOutcome(job).note
  const reviewCount = safeCount(job.result, 'criteria_needs_review_count')
  if (reviewCount > 0) return `${reviewCount} 道题的判定点需要审核，本任务不计为分析成功。`
  if (job.result.outcome === 'complete') return '基础分析已保存。完整状态见“处理结果”，明确无匹配的分类不算失败。'
  if (job.result.outcome === 'partial') return '已有分析已保存，仍有资料需处理；具体原因见“处理结果”。'
  return '分析任务已结束，请核对各项结果。'
}

async function chooseFiles(event: Event): Promise<void> {
  const input = event.currentTarget as HTMLInputElement
  const files = [...(input.files ?? [])]
  input.value = ''
  if (files.length === 0 || busy.value) return
  busy.value = true
  feedback.value = ''
  queueWarning.value = false
  const volume = importVolumeId.value || undefined
  let submitted = 0
  let unknown = 0
  queuedFiles.value = files.map(({ name }) => ({ name, state: '等待上传' }))
  for (const [index, file] of files.entries()) {
    const row = queuedFiles.value[index]!
    if (!/\.(docx|pdf)$/i.test(file.name) || !file.size || file.size > 200 * 1024 * 1024) {
      row.failed = true
      row.state = !file.size ? '空文件，请重新选择' : file.size > 200 * 1024 * 1024 ? '超过 200 MB' : '仅支持 .docx 和 .pdf'
      continue
    }
    let submitting = false
    try {
      row.state = '正在安全上传'
      const upload = await questionBankApi.stageImport(file)
      row.state = '正在核对导入请求'
      const request = await questionBankApi.createImportRequest(upload.upload_id)
      submitting = true
      row.state = '正在提交任务'
      const job = await questionBankApi.submitImportJob(request.request_id, volume)
      jobStore.track(job, { announce: announceNewJobs })
      row.state = `已提交任务 #${job.id}`
      submitted++
    } catch (error) {
      row.failed = true
      if (submitting && isAmbiguousWriteError(error)) {
        unknown++
        row.state = '提交结果待核对'
      } else {
        row.state = submitting ? '提交失败' : '上传或核对失败'
      }
    }
  }
  busy.value = false
  queueWarning.value = submitted < files.length
  const failed = files.length - submitted - unknown
  feedback.value = [
    submitted ? `${submitted} 份已提交，可在任务记录查看进度。` : '',
    failed ? `${failed} 份未提交，请检查后重新选择这些文件。` : '',
    unknown ? `${unknown} 份提交结果不明，请先查看任务记录，避免重复上传。` : '',
  ].join('')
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
      message: `将对已选 ${count} 道题分析入库。${analysisIntakeCostNote(analysisRequestPlan(count, count, preview.link_plan?.request_limit))}${chapterTypeCostNote(preview)}`, confirmLabel: '启动' })) return
    submitting = true
    const job = await questionBankApi.submitTagging(
      ids, volumeId, undefined, undefined, false, undefined,
      preview.planned_requests ? { ...preview, confirmed: true, request_limit: preview.planned_requests } : undefined,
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
      <TSelect v-select-input class="app-select" v-model="importVolumeId" :disabled="busy" aria-label="选择导入试卷的教材册别">
        <TOption value="" label="不指定（仅按文件名推断）" />
        <TOption v-for="volume in volumeOptions" :key="volume.id" :value="volume.id" :label="(volume.label)" />
      </TSelect>
      
    </label>

    <div class="qb-jobs__actions">
      <label class="qb-file-picker">
        <input type="file" accept=".docx,.pdf" multiple :disabled="busy || volumeState === 'loading'" @change="chooseFiles">
        <span>
          <strong>{{ busy ? '正在处理…' : '选择 Word / PDF' }}</strong>
          <small>可多选 .docx 和 .pdf，每份不超过 200 MB。选好后立即上传。</small>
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

    <ul v-if="queuedFiles.length" class="qb-upload-queue" aria-label="本次文件队列">
      <li v-for="(file, index) in queuedFiles" :key="index" :class="{ 'is-error': file.failed }">
        <span>{{ file.name }}</span><strong>{{ file.state }}</strong>
      </li>
    </ul>

    <AppButton v-if="pendingTaxonomyCount || !['ready', 'empty'].includes(pendingTaxonomyState)" class="justify-self-start" variant="secondary"
      @click="emit('reviewTaxonomy')">查看分类储备 <span class="app-button__count">新词观察 {{ pendingTaxonomyLabel }}</span></AppButton>
    <details v-if="jobs.length" class="qb-job-history">
      <summary>查看任务记录（{{ jobs.length }}）</summary>
      <div class="qb-job-list">
        <article v-for="job in jobs" :key="job.id" class="qb-job">
          <header>
            <div>
              <strong>{{ job.payload.recover_of_job_id ? '本地恢复' : jobTypeLabels[job.job_type] }} #{{ job.id }}</strong>
              <span>{{ job.job_type === 'question_import' && TERMINAL_JOB_STATUSES.has(job.status)
                ? questionImportOutcome(job).label
                : statusLabels[job.status] || job.status }} · {{ Math.round(job.progress * 100) }}%</span>
            </div>
            <progress :value="job.progress" max="1">{{ Math.round(job.progress * 100) }}%</progress>
          </header>
          <p v-if="job.job_type !== 'chapter_type_organize'">{{ jobCompletionNote(job) }}</p>
          <template v-for="summary in [chapterTypeJobSummary(job, jobStore.jobs)]" :key="summary?.note ?? job.id">
            <details v-if="summary?.chapters.length" class="qb-import-detail">
              <summary>{{ summary.note }}</summary>
              <div v-for="chapter in summary.chapters" :key="chapter.label" class="qb-import-detail__group">
                <p>{{ chapter.label }}已整理题型 · 新增 {{ chapter.newTypeCount }} 类 · 本次处理 {{ chapter.questionCount }} 题 · 待归类 {{ chapter.unclassifiedCount }} 题</p>
                <p v-for="type in chapter.types" :key="type.name">{{ type.name }} · {{ type.questionCount }} 题</p>
              </div>
            </details>
            <p v-else-if="summary" role="status">{{ summary.note }}</p>
          </template>
          <template v-if="job.job_type === 'question_import' && TERMINAL_JOB_STATUSES.has(job.status)">
            <div v-for="(file, index) in recordList(job.result.files)" :key="index">
              <strong v-if="typeof file.filename === 'string'">{{ file.filename }}</strong>
              <p v-if="importFileCounts(file)">{{ importFileCounts(file) }}</p>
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
                  <h4>答案不同，需核对</h4>
                  <p class="qb-import-detail__note">新入库的题已标记为待复核，请核对答案后确认。</p>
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
            <FeedbackBanner v-else-if="job.job_type !== 'question_import' && job.result.outcome === 'partial'" tone="warning">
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
            <AppButton v-if="job.job_type === 'tagging_sync' && TERMINAL_JOB_STATUSES.has(job.status)"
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
