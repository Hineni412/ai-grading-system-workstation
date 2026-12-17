import { computed, onScopeDispose, ref, toRaw, type Ref } from 'vue'
import { defineStore } from 'pinia'

import {
  questionBankApi,
  type ChapterExamProfile,
  type ExamReferenceProfile,
  type EntranceProfileReport,
  type QuestionSkillIndex,
  type QuestionBankDetail,
  type QuestionBankFilters,
  type QuestionBankListItem,
  type QuestionBankListResponse,
  type QuestionBankPaper,
  type QuestionBankPaperListResponse,
  type QuestionBankPaperMetadataInput,
  type QuestionBankPaperMetadataResult,
  type QuestionBankWriteResult,
  type QuestionRepairKind,
  type QuestionRepairPreview,
} from '../api/question-bank'
import { ApiError } from '../api/errors'
import { onRemoteApiDataWritten } from '../api/client'
import { subscribeTaskUpdates } from '../api/jobs'
import { catalogRead, tagQuestions } from '../components/question-bank/entry-reads'
import type { PaperQuestionRef } from '../components/question-bank/paper-analysis-status'

export type QuestionBankListState =
  | 'idle'
  | 'loading'
  | 'ready'
  | 'empty'
  | 'error'
  | 'stale-error'

export type QuestionBankDetailState =
  | 'idle'
  | 'loading'
  | 'ready'
  | 'error'

export type QuestionBankListLoader = (
  filters: QuestionBankFilters,
  signal?: AbortSignal,
) => Promise<QuestionBankListResponse>

export type QuestionBankDetailLoader = (
  questionId: number,
  signal?: AbortSignal,
) => Promise<QuestionBankDetail>

export interface QuestionBankWriteApi {
  softDelete(
    questionId: number,
    expectedRevision: string,
    signal?: AbortSignal,
  ): Promise<QuestionBankWriteResult>
  restore(
    questionId: number,
    expectedRevision: string,
    signal?: AbortSignal,
  ): Promise<QuestionBankWriteResult>
}

export interface QuestionBankPaperWriteApi {
  updatePaperMetadata(
    paperId: number,
    expectedUpdatedAt: string,
    metadata: QuestionBankPaperMetadataInput,
    signal?: AbortSignal,
  ): Promise<QuestionBankPaperMetadataResult>
}

const MAX_BATCH_SELECTION = 500
const MAX_LIST_SNAPSHOTS = 12

function waitForRead<T>(request: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return request
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(new DOMException('Aborted', 'AbortError'))
    if (signal.aborted) onAbort()
    else signal.addEventListener('abort', onAbort, { once: true })
    request.then(
      value => { signal.removeEventListener('abort', onAbort); resolve(value) },
      error => { signal.removeEventListener('abort', onAbort); reject(error) },
    )
  })
}

function listSnapshotKey(filters: QuestionBankFilters): string {
  return JSON.stringify(Object.entries(filters)
    .filter(([, value]) => value !== undefined)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([key, value]) => [key, Array.isArray(value) ? [...value].sort() : value]))
}

function copyFilters(filters: QuestionBankFilters): QuestionBankFilters {
  return {
    ...filters,
    questionTypes: [...(filters.questionTypes ?? [])],
    essayTerms: [...(filters.essayTerms ?? [])],
    questionIds: [...(filters.questionIds ?? [])],
    skillKeys: [...(filters.skillKeys ?? [])],
    typeKeys: [...(filters.typeKeys ?? [])],
    curriculumVolumeIds: [...(filters.curriculumVolumeIds ?? [])],
    curriculumSections: [...(filters.curriculumSections ?? [])],
    errorTypes: [...(filters.errorTypes ?? [])],
    errorPatternCategories: [...(filters.errorPatternCategories ?? [])],
    paperIds: [...(filters.paperIds ?? [])],
    years: [...(filters.years ?? [])],
    examTypes: [...(filters.examTypes ?? [])],
    grades: [...(filters.grades ?? [])],
    examScopes: [...(filters.examScopes ?? [])],
    knowledgePoints: [...(filters.knowledgePoints ?? [])],
    abilities: [...(filters.abilities ?? [])],
    methods: [...(filters.methods ?? [])],
    thoughts: [...(filters.thoughts ?? [])],
    models: [...(filters.models ?? [])],
    specialTypes: [...(filters.specialTypes ?? [])],
    studentLevels: [...(filters.studentLevels ?? [])],
    teachingStages: [...(filters.teachingStages ?? [])],
    subSkills: [...(filters.subSkills ?? [])],
  }
}

function safeMessage(): string {
  return '题库暂时无法更新，请稍后重试。'
}

function copyDetail(value: QuestionBankDetail): QuestionBankDetail {
  return structuredClone(toRaw(value))
}

export const useQuestionBankStore = defineStore('question-bank', () => {
  const skillIndexes = ref(new Map<string, QuestionSkillIndex>())
  const chapterExamProfiles = ref(new Map<string, ChapterExamProfile>())
  const examReferenceProfiles = ref(new Map<string, ExamReferenceProfile>())
  const entranceProfiles = ref(new Map<string, EntranceProfileReport>())
  const readRevision = ref(0)

  function profileReader<T>(profiles: Ref<Map<string, T>>) {
    const pending = new Map<string, Promise<T>>()

    function read(key: string, fetch: () => Promise<T>, signal?: AbortSignal): Promise<T> {
      const cached = profiles.value.get(key)
      if (cached) return waitForRead(Promise.resolve(cached), signal)

      let request = pending.get(key)
      if (!request) {
        const created = fetch().then(value => {
          if (pending.get(key) !== created) throw new DOMException('Aborted', 'AbortError')
          profiles.value.set(key, value)
          return value
        }).finally(() => {
          if (pending.get(key) === created) pending.delete(key)
        })
        pending.set(key, created)
        request = created
      }
      return waitForRead(request, signal)
    }

    function clear() {
      profiles.value.clear()
      pending.clear()
    }

    return { read, clear }
  }

  const skillReads = profileReader(skillIndexes)
  const chapterReads = profileReader(chapterExamProfiles)
  const examReferenceReads = profileReader(examReferenceProfiles)
  const entranceReads = profileReader(entranceProfiles)
  const listSnapshots = new Map<string, QuestionBankListResponse>()
  let paperListRevision = 0
  let paperSaveRoute: string | null = null
  let paperDeletionUpdatesPending = false
  function invalidatePaperMetadataReads(): void {
    paperListRevision += 1
    chapterReads.clear()
    listSnapshots.clear()
    invalidateRepairPreviews()
  }
  function invalidateReadSnapshots(): void {
    readRevision.value += 1
    invalidatePaperMetadataReads()
    skillReads.clear()
    examReferenceReads.clear()
    entranceReads.clear()
    papers.value = papers.value.map(paper => ({ ...paper, analysis_loaded: false }))
    paperAnalysisRequests.clear()
    cancelQuestionRead()
  }
  // The editor writes a draft and then its approval. Refresh once, even if
  // approval fails and all that persisted was the draft.
  const criterionSaves = new Map<number, boolean>()
  async function saveCriterionReview(id: number, persist: () => Promise<boolean>) {
    if (criterionSaves.has(id)) return false
    criterionSaves.set(id, false)
    try {
      return await persist()
    } finally {
      const written = criterionSaves.get(id)
      criterionSaves.delete(id)
      if (written) invalidateReadSnapshots()
    }
  }
  function onDataWritten(event: Event): void {
    const route = String((event as CustomEvent<string>).detail)
    const criterion = route.match(/^\/api\/question-bank\/criteria\/questions\/(\d+)\/(?:drafts|review)$/)
    if (criterion && criterionSaves.has(Number(criterion[1]))) {
      criterionSaves.set(Number(criterion[1]), true)
      return
    }
    // The saving action applies its response and decides whether analysis changed.
    if (route !== paperSaveRoute && route.startsWith('/api/question-bank/')) invalidateReadSnapshots()
  }
  window.addEventListener('api-data-written', onDataWritten)
  onScopeDispose(onRemoteApiDataWritten(path => {
    if (path.startsWith('/api/question-bank/')) invalidateReadSnapshots()
  }))
  onScopeDispose(() => window.removeEventListener('api-data-written', onDataWritten))
  const unsubscribe = subscribeTaskUpdates(updates => {
    if (updates?.some(update => update[0] === 'question-bank')) {
      paperDeletionUpdatesPending = false
      invalidateReadSnapshots()
    } else if (updates === null && paperDeletionUpdatesPending) {
      invalidateReadSnapshots()
    }
  })
  onScopeDispose(unsubscribe)

  function loadSkillIndex(volumeId: string, signal?: AbortSignal): Promise<QuestionSkillIndex> {
    return skillReads.read(volumeId, () => questionBankApi.skillIndex(volumeId), signal)
  }

  function loadExamReference(volumeId?: string, signal?: AbortSignal): Promise<ExamReferenceProfile> {
    return examReferenceReads.read(volumeId ?? '*', () => questionBankApi.examReference(volumeId, undefined), signal)
  }

  function loadEntranceProfile(volumeId: string, signal?: AbortSignal): Promise<EntranceProfileReport> {
    return entranceReads.read(volumeId, () => questionBankApi.entranceProfile(volumeId, signal), signal)
  }

  function loadChapterExamProfile(volumeId: string, signal?: AbortSignal): Promise<ChapterExamProfile> {
    return chapterReads.read(volumeId, () => questionBankApi.chapterExamProfile(volumeId), signal)
  }

  const appliedFilters = ref<QuestionBankFilters>({})
  const filterDraft = ref<QuestionBankFilters>({})
  const papers = ref<QuestionBankPaper[]>([])
  const papersState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const paperAnalysisRequests = new Map<string, Promise<void>>()
  let papersRequest: Promise<void> | null = null
  const paperWriteState = ref<'idle' | 'saving' | 'conflict' | 'error'>('idle')
  const paperWriteMessage = ref('')
  const questions = ref<QuestionBankListItem[]>([])
  const total = ref(0)
  const page = ref(1)
  const pageSize = ref(20)
  const totalPages = ref(0)
  const listState = ref<QuestionBankListState>('idle')
  const listError = ref('')
  const listUpdatedAt = ref('')
  const questionReadVersion = ref(0)

  const selectedQuestionIds = ref<number[]>([])
  const selectedQuestionId = ref<number | null>(null)
  // 试卷卡片状态（任务↔试卷对应表、未完成题号）放在 store 层：
  // 打开试卷再返回试卷库时组件会重建，持久化后旧状态立即显示、后台再校对。
  const paperQuestionRefs = ref(new Map<number, PaperQuestionRef>())
  const paperJobLinks = ref(new Map<number, number>())
  const paperIncompleteNumbers = ref(new Map<number, string[]>())
  const detail = ref<QuestionBankDetail | null>(null)
  const detailState = ref<QuestionBankDetailState>('idle')
  const detailError = ref('')
  const writeState = ref<'idle' | 'saving' | 'conflict' | 'error'>('idle')
  const writeMessage = ref('')
  const lastDeleted = ref<{
    question: QuestionBankDetail
    revision: string
    restoreError?: string
  } | null>(null)

  // 待处理卡片和补齐弹窗共用缺失清单，题库写入后重新读取。
  const repairPreviews = ref(new Map<QuestionRepairKind, QuestionRepairPreview>())
  const repairPreviewRequests = new Map<QuestionRepairKind, Promise<QuestionRepairPreview>>()
  const repairPreviewLoading = ref(new Set<QuestionRepairKind>())

  function loadRepairPreview(
    kind: QuestionRepairKind,
    signal?: AbortSignal,
  ): Promise<QuestionRepairPreview> {
    const key = kind
    const cached = repairPreviews.value.get(key)
    if (cached) return waitForRead(Promise.resolve(cached), signal)
    const request = repairPreviewRequests.get(key)
    if (!request) {
      // 发起方的中止信号直接传给请求；加入在途请求的中止只结束自己的等待。
      function clearIfCurrent() {
        if (repairPreviewRequests.get(key) === created) {
          repairPreviewRequests.delete(key)
          repairPreviewLoading.value.delete(key)
        }
      }
      const created = questionBankApi.repairPreview(kind, signal)
        .then(value => {
          if (signal?.aborted || repairPreviewRequests.get(key) !== created) {
            throw new DOMException('Aborted', 'AbortError')
          }
          repairPreviews.value.set(key, value)
          return value
        })
        .finally(() => {
          signal?.removeEventListener('abort', clearIfCurrent)
          clearIfCurrent()
        })
      repairPreviewRequests.set(key, created)
      repairPreviewLoading.value.add(key)
      signal?.addEventListener('abort', clearIfCurrent, { once: true })
      return created
    }
    return waitForRead(request, signal)
  }

  function invalidateRepairPreviews(): void {
    const keys = new Set([...repairPreviews.value.keys(), ...repairPreviewRequests.keys()])
    for (const key of keys) {
      repairPreviews.value.delete(key)
      repairPreviewRequests.delete(key)
      repairPreviewLoading.value.delete(key)
    }
  }

  let listGeneration = 0
  let listRequestKey: string | null = null
  let listRequest: Promise<void> | null = null
  let listController: AbortController | null = null
  let detailGeneration = 0
  let detailController: AbortController | null = null

  const selectedCount = computed(() => selectedQuestionIds.value.length)
  const selectedOnPageCount = computed(() => {
    const selected = new Set(selectedQuestionIds.value)
    return questions.value.filter(({ id }) => selected.has(id)).length
  })
  const hiddenSelectionCount = computed(
    () => selectedCount.value - selectedOnPageCount.value,
  )
  const selectionIsFull = computed(
    () => selectedCount.value >= MAX_BATCH_SELECTION,
  )

  async function loadPapers(
    loader?: (
      signal?: AbortSignal,
    ) => Promise<QuestionBankPaperListResponse>,
  ): Promise<void> {
    if (papersRequest) return papersRequest
    const prepared = !loader && papersState.value === 'idle' ? catalogRead.take() : undefined
    if (prepared) {
      papers.value = prepared.items
      papersState.value = 'ready'
      return
    }
    // 已有数据时保持 ready 静默刷新，避免列表被 loading 占位整体卸载（全屏闪动）。
    if (papers.value.length === 0) {
      papersState.value = 'loading'
    }
    papersRequest = (async () => {
      try {
        for (;;) {
          const revision = paperListRevision
          const result = await (loader ? loader() : catalogRead.read())
          if (revision !== paperListRevision) continue
          papers.value = result.items
          papersState.value = 'ready'
          break
        }
      } catch {
        if (papers.value.length === 0) papersState.value = 'error'
      } finally {
        papersRequest = null
      }
    })()
    return papersRequest
  }

  function loadPaperAnalysis(paperIds: number[]): Promise<void> {
    const selected = new Set(paperIds)
    const requested = papers.value.filter(paper => selected.has(paper.id) && paper.analysis_loaded === false)
      .sort((left, right) => left.id - right.id)
    if (!requested.length) return Promise.resolve()
    const key = requested.map(paper => `${paper.id}:${paper.updated_at}`).join(',')
    const pending = paperAnalysisRequests.get(key)
    if (pending) return pending
    const created = questionBankApi.listPapers(undefined, false, true, requested.map(paper => paper.id)).then(response => {
      if (paperAnalysisRequests.get(key) !== created) return
      const values = new Map(response.items.map(paper => [paper.id, paper]))
      papers.value = papers.value.map(paper => {
        const value = values.get(paper.id)
        return value && value.updated_at === paper.updated_at ? value : paper
      })
    }).finally(() => {
      if (paperAnalysisRequests.get(key) === created) paperAnalysisRequests.delete(key)
    })
    paperAnalysisRequests.set(key, created)
    return created
  }

  function resetPaperWriteStatus(): void {
    if (paperWriteState.value === 'saving') return
    paperWriteState.value = 'idle'
    paperWriteMessage.value = ''
  }

  async function updatePaperMetadata(
    paperId: number,
    metadata: QuestionBankPaperMetadataInput,
    api: QuestionBankPaperWriteApi = questionBankApi,
    reload: (
      signal?: AbortSignal,
    ) => Promise<QuestionBankPaperListResponse> = questionBankApi.listPapers,
  ): Promise<QuestionBankPaperMetadataResult | null> {
    if (paperWriteState.value === 'saving') return null
    const paper = papers.value.find(({ id }) => id === paperId)
    if (!paper) {
      paperWriteState.value = 'error'
      paperWriteMessage.value = '这份试卷已不在当前列表，请重新读取试卷库。'
      return null
    }
    paperWriteState.value = 'saving'
    paperWriteMessage.value = ''
    paperSaveRoute = `/api/question-bank/papers/${paperId}`
    try {
      const result = await api.updatePaperMetadata(
        paperId,
        paper.updated_at,
        { ...metadata },
      )
      if (result.id !== paperId) throw new Error('Paper metadata scope mismatch')
      const { display_only: displayOnly, ...updated } = result
      const index = papers.value.findIndex(({ id }) => id === paperId)
      if (index >= 0) {
        papers.value[index] = {
          ...papers.value[index]!,
          ...updated,
        }
      }
      if (!displayOnly) invalidateReadSnapshots()
      else if (paper.updated_at !== updated.updated_at) invalidatePaperMetadataReads()
      paperWriteState.value = 'idle'
      paperWriteMessage.value = '试卷资料已经保存。'
      return result
    } catch (error) {
      if (error instanceof ApiError && error.code === 'paper_metadata_conflict') {
        paperWriteState.value = 'conflict'
        paperWriteMessage.value = '这份试卷刚刚在别处更新。卡片已刷新，你当前填写的内容仍然保留，请核对后再次保存。'
        await loadPapers(reload)
      } else {
        paperWriteState.value = 'error'
        paperWriteMessage.value = '试卷资料没有保存，你当前填写的内容仍然保留。'
      }
      return null
    } finally {
      paperSaveRoute = null
    }
  }

  function cancelQuestionRead(expectedVersion?: number): void {
    if (expectedVersion !== undefined && expectedVersion !== questionReadVersion.value) return
    questionReadVersion.value += 1
    listController?.abort()
    listController = null
    listRequestKey = null
    listRequest = null
    listGeneration += 1
    if (listState.value === 'loading') {
      listState.value = questions.value.length ? 'ready' : 'idle'
    }
  }

  function loadQuestions(
    filters: QuestionBankFilters = {},
    loader: QuestionBankListLoader = questionBankApi.listQuestions,
  ): Promise<void> {
    questionReadVersion.value += 1
    const requested = copyFilters(filters)
    const key = loader === questionBankApi.listQuestions ? listSnapshotKey(requested) : null
    if (key && key === listRequestKey && listRequest) return listRequest
    listController?.abort()
    const controller = new AbortController()
    listController = controller
    const generation = ++listGeneration
    const revision = paperListRevision
    appliedFilters.value = requested
    listError.value = ''

    function showResult(result: QuestionBankListResponse): void {
      questions.value = result.items
      total.value = result.total
      page.value = result.page
      pageSize.value = result.page_size
      totalPages.value = result.total_pages
      listState.value = result.total === 0 ? 'empty' : 'ready'
    }

    const cached = key ? listSnapshots.get(key) : undefined
    if (cached) showResult(structuredClone(cached))
    else listState.value = 'loading'

    const request = (async () => {
      try {
        const result = key
          ? tagQuestions.take(requested) ?? await tagQuestions.read(controller.signal, requested)
          : await loader(requested, controller.signal)
        if (generation !== listGeneration || controller.signal.aborted) return
        if (
          result.page !== (requested.page ?? 1)
          || result.page_size !== (requested.pageSize ?? 20)
        ) {
          throw new Error('Question list scope mismatch')
        }
        showResult(result)
        listUpdatedAt.value = new Date().toISOString()
        if (key && paperListRevision === revision) {
          listSnapshots.delete(key)
          listSnapshots.set(key, structuredClone(toRaw(result)))
          if (listSnapshots.size > MAX_LIST_SNAPSHOTS) {
            const oldest = listSnapshots.keys().next().value
            if (oldest !== undefined) listSnapshots.delete(oldest)
          }
        }
      } catch {
        if (generation !== listGeneration || controller.signal.aborted) return
        listError.value = safeMessage()
        listState.value = questions.value.length > 0 ? 'stale-error' : 'error'
      }
    })().finally(() => {
      if (listController === controller) {
        listController = null
        listRequestKey = null
        listRequest = null
      }
    })
    listRequestKey = key
    listRequest = request
    return request
  }

  function toggleQuestionSelection(questionId: number, selected?: boolean): boolean {
    const next = new Set(selectedQuestionIds.value)
    const shouldSelect = selected ?? !next.has(questionId)
    if (shouldSelect) {
      if (!next.has(questionId) && next.size >= MAX_BATCH_SELECTION) return false
      next.add(questionId)
    } else {
      next.delete(questionId)
    }
    selectedQuestionIds.value = [...next]
    return true
  }

  function selectCurrentPage(selected: boolean): void {
    const next = new Set(selectedQuestionIds.value)
    if (!selected) {
      for (const question of questions.value) next.delete(question.id)
    } else {
      for (const question of questions.value) {
        if (next.size >= MAX_BATCH_SELECTION) break
        next.add(question.id)
      }
    }
    selectedQuestionIds.value = [...next]
  }

  function clearSelection(): void {
    selectedQuestionIds.value = []
  }

  async function selectQuestion(
    questionId: number | null,
    loader: QuestionBankDetailLoader = questionBankApi.getQuestion,
  ): Promise<void> {
    detailController?.abort()
    detailController = null
    detailGeneration += 1
    selectedQuestionId.value = questionId
    detail.value = null
    detailError.value = ''
    if (questionId === null) {
      detailState.value = 'idle'
      return
    }

    const controller = new AbortController()
    detailController = controller
    const generation = detailGeneration
    detailState.value = 'loading'
    try {
      const result = await loader(questionId, controller.signal)
      if (
        generation !== detailGeneration
        || controller.signal.aborted
        || selectedQuestionId.value !== questionId
      ) return
      detail.value = result
      detailState.value = 'ready'
    } catch {
      if (
        generation !== detailGeneration
        || controller.signal.aborted
        || selectedQuestionId.value !== questionId
      ) return
      detailError.value = '题目详情暂时无法打开，请稍后重试。'
      detailState.value = 'error'
    } finally {
      if (detailController === controller) detailController = null
    }
  }

  async function deleteCurrent(api: QuestionBankWriteApi = questionBankApi): Promise<boolean> {
    if (!detail.value || writeState.value === 'saving') return false
    const snapshot = copyDetail(detail.value)
    writeState.value = 'saving'
    writeMessage.value = ''
    try {
      const result = await api.softDelete(snapshot.id, snapshot.revision)
      lastDeleted.value = {
        question: snapshot,
        revision: result.revision,
      }
      removeQuestion(snapshot.id)
      writeState.value = 'idle'
      writeMessage.value = '题目已移出当前题库，可立即恢复。'
      return true
    } catch (error) {
      writeState.value = error instanceof ApiError && error.code === 'question_write_conflict'
        ? 'conflict'
        : 'error'
      writeMessage.value = writeState.value === 'conflict'
        ? '这道题刚刚被更新，请重新载入后再删除。'
        : '删除没有完成，题目保持不变。'
      return false
    }
  }

  async function restoreLastDeleted(
    api: QuestionBankWriteApi = questionBankApi,
  ): Promise<boolean> {
    if (!lastDeleted.value || writeState.value === 'saving') return false
    const pending = lastDeleted.value
    pending.restoreError = ''
    writeState.value = 'saving'
    writeMessage.value = ''
    try {
      const result = await api.restore(pending.question.id, pending.revision)
      const restored = {
        ...pending.question,
        revision: result.revision,
        tags: result.tags,
      }
      invalidateReadSnapshots()
      questions.value.unshift(restored)
      total.value += 1
      lastDeleted.value = null
      writeState.value = 'idle'
      writeMessage.value = '题目已经恢复。'
      await selectQuestion(restored.id, async () => restored)
      return true
    } catch (error) {
      writeState.value = error instanceof ApiError && error.code === 'question_write_conflict'
        ? 'conflict'
        : 'error'
      writeMessage.value = '恢复没有完成，请重新载入题库后核对。'
      pending.restoreError = writeMessage.value
      return false
    }
  }

  function removeQuestion(questionId: number): void {
    invalidateReadSnapshots()
    const index = questions.value.findIndex(({ id }) => id === questionId)
    if (index >= 0) {
      questions.value.splice(index, 1)
      total.value = Math.max(0, total.value - 1)
    }
    toggleQuestionSelection(questionId, false)
    if (selectedQuestionId.value === questionId) {
      selectedQuestionId.value = null
      detail.value = null
      detailState.value = 'idle'
    }
  }

  function removeDeletedPapers(paperIds: readonly number[], updatesPending: boolean): void {
    const deleted = new Set(paperIds)
    paperDeletionUpdatesPending ||= updatesPending
    paperListRevision += 1
    papers.value = papers.value.filter(paper => !deleted.has(paper.id))
  }

  return {
    skillIndexes,
    chapterExamProfiles,
    readRevision,
    loadSkillIndex,
    loadExamReference,
    examReferenceProfiles,
    loadEntranceProfile,
    entranceProfiles,
    loadChapterExamProfile,
    invalidateReadSnapshots,
    saveCriterionReview,
    cancelQuestionRead,
    appliedFilters,
    filterDraft,
    papers,
    loadPaperAnalysis,
    papersState,
    paperWriteState,
    paperWriteMessage,
    questions,
    total,
    page,
    pageSize,
    totalPages,
    listState,
    listError,
    listUpdatedAt,
    questionReadVersion,
    selectedQuestionIds,
    paperQuestionRefs,
    paperJobLinks,
    paperIncompleteNumbers,
    selectedCount,
    selectedOnPageCount,
    hiddenSelectionCount,
    selectionIsFull,
    selectedQuestionId,
    detail,
    detailState,
    detailError,
    writeState,
    writeMessage,
    lastDeleted,
    repairPreviews,
    repairPreviewLoading,
    loadRepairPreview,
    invalidateRepairPreviews,
    loadPapers,
    removeDeletedPapers,
    resetPaperWriteStatus,
    updatePaperMetadata,
    loadQuestions,
    toggleQuestionSelection,
    selectCurrentPage,
    clearSelection,
    selectQuestion,
    deleteCurrent,
    restoreLastDeleted,
    removeQuestion,
  }
})
