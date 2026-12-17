import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'

import {
  assemblyApi,
  defaultPaperRules,
  type AssemblyDraft,
  type AssemblyExportSubmitFormat,
  type AssemblyLayoutMode,
  type AssemblyPreviewMode,
  type AssemblyQuestion,
  type AssemblyRecord,
  type AssemblySection,
} from '../api/assembly'
import { ApiError } from '../api/errors'
import type { JobResponse } from '../api/jobs'
import { useJobStore } from './jobs'
import { basketRead } from '../components/question-assembly/entry-reads'

export type AssemblyLoadState = 'idle' | 'loading' | 'ready' | 'empty' | 'error'
export type AssemblySaveState = 'idle' | 'saving' | 'conflict' | 'error'

export interface AssemblyStoreDependencies {
  api: typeof assemblyApi
}

const defaultDependencies: AssemblyStoreDependencies = { api: assemblyApi }

function emptyDraft(): AssemblyDraft {
  return {
    basket_ids: [],
    order_ids: [],
    sections: [],
    title: '',
    header_text: '',
    include_answer: true,
    layout_mode: 'sequential',
    preview_mode: 'teacher',
    revision: '0'.repeat(64),
  }
}

function cleanQuestionIds(values: readonly number[]): number[] {
  const result: number[] = []
  const seen = new Set<number>()
  for (const value of values) {
    if (!Number.isSafeInteger(value) || value <= 0 || seen.has(value)) continue
    seen.add(value)
    result.push(value)
    if (result.length >= 500) break
  }
  return result
}

function sameQuestionOrder(
  left: readonly number[],
  right: readonly number[],
): boolean {
  return left.length === right.length
    && left.every((questionId, index) => questionId === right[index])
}

function draftPayload(draft: AssemblyDraft): AssemblyDraft {
  return {
    ...draft,
    basket_ids: cleanQuestionIds(draft.basket_ids),
    order_ids: cleanQuestionIds(draft.order_ids).filter((id) => draft.basket_ids.includes(id)),
    sections: draft.sections.map((section) => ({
      ...section,
      question_ids: cleanQuestionIds(section.question_ids).filter((id) => draft.basket_ids.includes(id)),
    })),
  }
}

function safeMessage(error: unknown): string {
  if (error instanceof ApiError && error.code === 'assembly_practice_rule') return error.message
  if (error instanceof ApiError && error.code === 'assembly_draft_conflict') {
    return '组卷草稿已经被另一个窗口更新，请重新加载后再保存。'
  }
  return '组卷工作台暂时无法更新，请稍后重试。'
}

export const useAssemblyStore = defineStore('assembly', () => {
  const jobs = useJobStore()
  const draft = ref<AssemblyDraft>(emptyDraft())
  const questions = ref<AssemblyQuestion[]>([])
  const missingQuestionIds = ref<number[]>([])
  const records = ref<AssemblyRecord[]>([])
  const loadState = ref<AssemblyLoadState>('idle')
  const questionsState = ref<AssemblyLoadState>('idle')
  const recordsState = ref<AssemblyLoadState>('idle')
  const saveState = ref<AssemblySaveState>('idle')
  const message = ref('')
  const exportJobId = ref<number | null>(null)
  const exportJob = computed(() => exportJobId.value === null ? null : jobs.jobs[exportJobId.value] ?? null)
  const refreshingExportDraft = ref(false)
  const trainingSource = ref<{ revision: string; draftId: string } | null>(null)
  try { trainingSource.value = JSON.parse(sessionStorage.getItem('assembly:training-source') ?? 'null') } catch { /* Empty session. */ }
  const trainingDraftId = computed(() => trainingSource.value?.revision === draft.value.revision ? trainingSource.value.draftId : '')
  function rememberTrainingDraft(draftId: string): void {
    trainingSource.value = { revision: draft.value.revision, draftId }
    try { sessionStorage.setItem('assembly:training-source', JSON.stringify(trainingSource.value)) } catch { /* Keep in memory. */ }
  }
  const submitting = ref(false)
  let dependencies = defaultDependencies
  let questionGeneration = 0

  const questionMap = computed(() => new Map(questions.value.map((item) => [item.id, item])))
  const orderedQuestions = computed(() => draft.value.order_ids
    .map((id) => questionMap.value.get(id))
    .filter((item): item is AssemblyQuestion => item !== undefined))
  const totalScore = computed(() => orderedQuestions.value.reduce(
    (sum, item) => sum + (item.score_value ?? 0),
    0,
  ))
  const selectedQuestionCount = computed(() => draft.value.order_ids.length)
  const canExport = computed(() => selectedQuestionCount.value > 0 && saveState.value === 'idle' && !refreshingExportDraft.value)

  function configure(next?: Partial<AssemblyStoreDependencies>): void {
    dependencies = { ...defaultDependencies, ...next }
  }

  async function load(next?: Partial<AssemblyStoreDependencies>): Promise<void> {
    configure(next)
    const first = loadState.value === 'idle' && !next
    loadState.value = 'loading'
    message.value = ''
    try {
      draft.value = first ? basketRead.take() ?? await basketRead.read() : await dependencies.api.getDraft()
      if (saveState.value !== 'saving') saveState.value = 'idle'
      loadState.value = draft.value.order_ids.length ? 'ready' : 'empty'
      await Promise.all([loadQuestions(true), loadRecords()])
    } catch (error) {
      loadState.value = 'error'
      message.value = safeMessage(error)
    }
  }

  async function loadQuestions(force = false, preview?: AssemblyQuestion): Promise<void> {
    const ids = [...draft.value.order_ids]
    const generation = ++questionGeneration
    if (!ids.length) {
      questions.value = []
      missingQuestionIds.value = []
      questionsState.value = 'empty'
      return
    }
    // 增量合并：只抓取尚未解析过的题目 id。题目内容在一次编辑会话内是
    // 稳定的，进入页面或恢复记录时的 force=true 才做全量刷新，避免每次
    // 保存都重拉全部（最多 500 题）富文本 payload。
    const keep = new Set(ids)
    const known = new Map(questions.value.filter(item => keep.has(item.id)).map(item => [item.id, item]))
    // 班级组卷已通过同一接口读取候选题。复用题面，保存和冲突恢复仍以服务端为准。
    if (!force && preview && keep.has(preview.id) && !known.has(preview.id)) {
      known.set(preview.id, preview)
    }
    const fetchIds = [...keep].filter(id => force || !known.has(id))
    try {
      let missing: number[] = []
      if (fetchIds.length) {
        questionsState.value = 'loading'
        if (!force && preview) questions.value = [...known.values()]
        const result = await dependencies.api.resolveQuestions(fetchIds)
        if (
          generation !== questionGeneration ||
          ids.join(',') !== draft.value.order_ids.join(',')
        ) return
        for (const item of result.items) if (keep.has(item.id)) known.set(item.id, item)
        missing = result.missing_question_ids
        for (const id of missing) known.delete(id)
      }
      if (
        generation !== questionGeneration ||
        ids.join(',') !== draft.value.order_ids.join(',')
      ) return
      questions.value = [...known.values()]
      missingQuestionIds.value = missing
      questionsState.value = known.size ? 'ready' : 'empty'
    } catch (error) {
      if (
        generation !== questionGeneration ||
        ids.join(',') !== draft.value.order_ids.join(',')
      ) return
      questionsState.value = 'error'
      message.value = safeMessage(error)
    }
  }

  async function loadRecords(): Promise<void> {
    recordsState.value = 'loading'
    try {
      const result = await dependencies.api.listRecords()
      records.value = result.items
      recordsState.value = result.items.length ? 'ready' : 'empty'
    } catch (error) {
      recordsState.value = 'error'
      message.value = safeMessage(error)
    }
  }

  async function finishExport(job: JobResponse): Promise<void> {
    void loadRecords()
    const previous = draft.value
    if (job.result.draft_cleared !== true || job.payload.draft_revision !== previous.revision || saveState.value !== 'idle') return

    refreshingExportDraft.value = true
    try {
      const current = await dependencies.api.getDraft()
      // A save or record restore started during the read owns the draft.
      if (draft.value !== previous || saveState.value !== 'idle') return
      draft.value = current
      loadState.value = current.order_ids.length ? 'ready' : 'empty'
      await loadQuestions()
    } catch (error) {
      if (draft.value === previous && saveState.value === 'idle') message.value = safeMessage(error)
    } finally {
      refreshingExportDraft.value = false
    }
  }

  watch(
    () => exportJob.value?.status === 'succeeded' ? exportJob.value.id : null,
    (id) => {
      const job = id === null ? null : jobs.jobs[id]
      if (job) void finishExport(job)
    },
  )

  // Draft saves are optimistic and serialized: every edit applies to the UI
  // at once, then a single in-flight PUT persists the latest draft. Edits
  // that arrive while a PUT runs coalesce into one follow-up PUT, which
  // reuses the revision the previous response returned.
  let saveRunning = false
  let saveQueued = false
  let saveQueuePromise: Promise<void> | null = null
  const saveWaiters: Array<(ok: boolean) => void> = []

  function enqueueSave(): Promise<boolean> {
    saveQueued = true
    saveState.value = 'saving'
    message.value = ''
    const done = new Promise<boolean>((resolve) => saveWaiters.push(resolve))
    if (!saveRunning) saveQueuePromise = runSaveQueue()
    return done
  }

  async function whenSaved(): Promise<boolean> {
    await saveQueuePromise
    return saveState.value === 'idle'
  }

  async function runSaveQueue(): Promise<void> {
    saveRunning = true
    try {
      while (saveQueued) {
        saveQueued = false
        const waiters = saveWaiters.splice(0)
        try {
          const response = await dependencies.api.saveDraft(
            draft.value.revision,
            draftPayload(draft.value),
          )
          // Edits made while this PUT was in flight stay applied; adopt only
          // the server-computed fields, never a superseded snapshot.
          draft.value = saveQueued
            ? {
                ...draft.value,
                revision: response.revision,
                rule_violations: response.rule_violations,
              }
            : response
          if (!saveQueued) {
            loadState.value = draft.value.order_ids.length ? 'ready' : 'empty'
          }
          for (const done of waiters) done(true)
        } catch (error) {
          saveQueued = false
          let restored = false
          // A failed edit reverts to the authoritative draft; nothing stays
          // half-applied and the message explains what happened.
          try {
            draft.value = await dependencies.api.getDraft()
            restored = true
            loadState.value = draft.value.order_ids.length ? 'ready' : 'empty'
            void loadQuestions(true)
          } catch { /* Keep the local draft when even the reload fails. */ }
          // 规则拒绝发生在写入前。仅在已恢复服务端草稿后解除未保存状态，调用者仍收到 false。
          if (restored && error instanceof ApiError && error.code === 'assembly_practice_rule') {
            saveState.value = 'idle'
            message.value = '本次选题未加入试卷篮。' + safeMessage(error)
          } else {
            saveState.value = error instanceof ApiError && error.code === 'assembly_draft_conflict'
              ? 'conflict'
              : 'error'
            message.value = safeMessage(error)
          }
          for (const done of waiters) done(false)
          for (const done of saveWaiters.splice(0)) done(false)
          // Edits queued during the reload were reverted and already failed.
          saveQueued = false
        }
      }
      if (saveState.value === 'saving') saveState.value = 'idle'
    } finally {
      saveRunning = false
    }
  }

  async function persistDraft(
    nextDraft: AssemblyDraft,
    skipQuestionReloadWhenOrderUnchanged: boolean,
    preview?: AssemblyQuestion,
  ): Promise<boolean> {
    const previousOrderIds = [...draft.value.order_ids]
    // Apply the edit immediately; the server stays the owner of revision and
    // rule_violations until its response lands.
    draft.value = {
      ...draftPayload(nextDraft),
      revision: draft.value.revision,
      rule_violations: draft.value.rule_violations,
    }
    loadState.value = draft.value.order_ids.length ? 'ready' : 'empty'
    if (
      !skipQuestionReloadWhenOrderUnchanged
      || !sameQuestionOrder(previousOrderIds, draft.value.order_ids)
    ) void loadQuestions(false, preview)
    return enqueueSave()
  }

  async function save(nextDraft = draft.value, preview?: AssemblyQuestion): Promise<boolean> {
    return persistDraft(nextDraft, false, preview)
  }

  async function addQuestions(questionIds: readonly number[], practiceRules = false): Promise<boolean> {
    const nextIds = cleanQuestionIds([...draft.value.basket_ids, ...questionIds])
    const nextOrder = cleanQuestionIds([...draft.value.order_ids, ...questionIds])
    return save({
      ...draft.value,
      practice_rules: draft.value.practice_rules === true ? defaultPaperRules() : draft.value.practice_rules || (practiceRules ? defaultPaperRules() : null),
      basket_ids: nextIds,
      order_ids: nextOrder.filter((id) => nextIds.includes(id)),
    })
  }

  async function removeQuestion(questionId: number): Promise<boolean> {
    return save({
      ...draft.value,
      basket_ids: draft.value.basket_ids.filter((id) => id !== questionId),
      order_ids: draft.value.order_ids.filter((id) => id !== questionId),
      sections: draft.value.sections.map((section) => ({
        ...section,
        question_ids: section.question_ids.filter((id) => id !== questionId),
      })),
    })
  }

  async function moveQuestion(questionId: number, direction: -1 | 1): Promise<boolean> {
    const section = draft.value.sections.find((item) => item.question_ids.includes(questionId))
    if (section) {
      const index = section.question_ids.indexOf(questionId)
      const nextIndex = index + direction
      if (index < 0 || nextIndex < 0 || nextIndex >= section.question_ids.length) return false
      const ids = [...section.question_ids]
      const [item] = ids.splice(index, 1)
      ids.splice(nextIndex, 0, item!)
      return save({
        ...draft.value,
        sections: draft.value.sections.map((item) => (
          item.id === section.id ? { ...item, question_ids: ids } : item
        )),
      })
    }

    const order = [...draft.value.order_ids]
    const index = order.indexOf(questionId)
    const nextIndex = index + direction
    if (index < 0 || nextIndex < 0 || nextIndex >= order.length) return false
    const [item] = order.splice(index, 1)
    order.splice(nextIndex, 0, item!)
    return save({ ...draft.value, order_ids: order })
  }

  async function moveQuestionBefore(questionId: number, beforeQuestionId: number): Promise<boolean> {
    if (questionId === beforeQuestionId) return false
    const section = draft.value.sections.find((item) => (
      item.question_ids.includes(questionId) && item.question_ids.includes(beforeQuestionId)
    ))
    if (section) {
      const ids = section.question_ids.filter((id) => id !== questionId)
      const targetIndex = ids.indexOf(beforeQuestionId)
      if (targetIndex < 0) return false
      ids.splice(targetIndex, 0, questionId)
      return save({
        ...draft.value,
        sections: draft.value.sections.map((item) => (
          item.id === section.id ? { ...item, question_ids: ids } : item
        )),
      })
    }

    const order = draft.value.order_ids.filter((id) => id !== questionId)
    const targetIndex = order.indexOf(beforeQuestionId)
    if (targetIndex < 0 || !draft.value.order_ids.includes(questionId)) return false
    order.splice(targetIndex, 0, questionId)
    return save({ ...draft.value, order_ids: order })
  }

  /**
   * Tile-grid drop: move a question to an anchor slot, optionally switching
   * its manual section at the same time. A null anchor appends to the end of
   * the target group (and to the global order).
   */
  async function moveQuestionToSlot(
    questionId: number,
    sectionId: string,
    anchorQuestionId: number | null,
    position: 'before' | 'after',
  ): Promise<boolean> {
    if (!draft.value.order_ids.includes(questionId)) return false
    const order = draft.value.order_ids.filter((id) => id !== questionId)
    let orderIndex = order.length
    if (anchorQuestionId !== null) {
      const anchorIndex = order.indexOf(anchorQuestionId)
      if (anchorIndex < 0) return false
      orderIndex = position === 'before' ? anchorIndex : anchorIndex + 1
    }
    order.splice(orderIndex, 0, questionId)
    const sections = draft.value.sections.map((section) => ({
      ...section,
      question_ids: section.question_ids.filter((id) => id !== questionId),
    }))
    if (sectionId) {
      const target = sections.find((section) => section.id === sectionId)
      if (!target) return false
      let sectionIndex = target.question_ids.length
      if (anchorQuestionId !== null) {
        const anchorIndex = target.question_ids.indexOf(anchorQuestionId)
        // An anchor from another section falls back to the end of this one.
        sectionIndex = anchorIndex < 0
          ? target.question_ids.length
          : position === 'before'
            ? anchorIndex
            : anchorIndex + 1
      }
      target.question_ids.splice(sectionIndex, 0, questionId)
    }
    return save({ ...draft.value, order_ids: order, sections })
  }

  async function updateSettings(patch: {
    title?: string
    header_text?: string
    include_answer?: boolean
    layout_mode?: AssemblyLayoutMode
    preview_mode?: AssemblyPreviewMode
  }): Promise<boolean> {
    return persistDraft({ ...draft.value, ...patch }, true)
  }

  async function replaceSections(sections: AssemblySection[]): Promise<boolean> {
    return save({ ...draft.value, sections, layout_mode: 'sections' })
  }

  async function submitExport(format: AssemblyExportSubmitFormat): Promise<JobResponse | null> {
    if (!await whenSaved()) return null
    if (!canExport.value || submitting.value) return null
    submitting.value = true
    message.value = ''
    try {
      const job = await dependencies.api.submitExport(
        draft.value.revision,
        format,
      )
      exportJobId.value = job.id
      jobs.track(job)
      return job
    } catch (error) {
      message.value = safeMessage(error)
      return null
    } finally {
      submitting.value = false
    }
  }

  async function retryExport(jobId: number): Promise<JobResponse | null> {
    if (submitting.value) return null
    submitting.value = true
    try {
      const job = await dependencies.api.retryExport(jobId)
      exportJobId.value = job.id
      jobs.track(job)
      return job
    } catch (error) {
      message.value = safeMessage(error)
      return null
    } finally {
      submitting.value = false
    }
  }

  async function deleteRecord(recordId: string): Promise<boolean> {
    try {
      const result = await dependencies.api.deleteRecord(recordId)
      if (result.deleted) records.value = records.value.filter((item) => item.id !== recordId)
      return result.deleted
    } catch (error) {
      message.value = safeMessage(error)
      return false
    }
  }

  async function restoreRecord(recordId: string): Promise<boolean> {
    // Restoring replaces the whole draft, so it must not race a queued save.
    await whenSaved()
    saveState.value = 'saving'
    message.value = ''
    try {
      draft.value = await dependencies.api.restoreRecord(recordId, draft.value.revision)
      saveState.value = 'idle'
      loadState.value = draft.value.order_ids.length ? 'ready' : 'empty'
      await loadQuestions(true)
      return true
    } catch (error) {
      saveState.value = error instanceof ApiError && error.code === 'assembly_draft_conflict'
        ? 'conflict'
        : 'error'
      message.value = safeMessage(error)
      return false
    }
  }

  return {
    draft,
    questions,
    missingQuestionIds,
    records,
    loadState,
    questionsState,
    recordsState,
    saveState,
    message,
    exportJob,
    trainingDraftId,
    rememberTrainingDraft,
    submitting,
    questionMap,
    orderedQuestions,
    totalScore,
    selectedQuestionCount,
    canExport,
    configure,
    load,
    loadQuestions,
    loadRecords,
    whenSaved,
    save,
    addQuestions,
    removeQuestion,
    moveQuestion,
    moveQuestionBefore,
    moveQuestionToSlot,
    updateSettings,
    replaceSections,
    submitExport,
    retryExport,
    deleteRecord,
    restoreRecord,
  }
})
