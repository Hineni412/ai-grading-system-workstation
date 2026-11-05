import { computed, ref, toRaw } from 'vue'
import { defineStore } from 'pinia'

import { isAmbiguousWriteError, ApiError } from '../api/errors'
import {
  assignTemplatePageRole,
  commitRegions,
  discardRegionDraft,
  fetchRegionReadiness,
  fetchRegionAutoProposal,
  fetchRegionWorkspace,
  retryRegionSnapshot,
  saveRegionDraft,
  uploadTemplate,
  type PageRole,
  type Region,
  type RegionCommitResponse,
  type RegionWorkspace,
} from '../api/template-regions'
import type { EditorState } from '../components/template-regions/TemplateRegionEditor.vue'

export type RegionLoadState = 'idle' | 'loading' | 'ready' | 'error'
export type RegionSaveState = 'idle' | 'saving' | 'saved' | 'conflict' | 'error'
export type TemplateUploadState = 'idle' | 'uploading' | 'error'
export type TemplateAssignmentState = 'idle' | 'saving' | 'error'

export const useTemplateRegionStore = defineStore('template-regions', () => {
  const sessionId = ref<number | null>(null)
  const workspace = ref<RegionWorkspace | null>(null)
  const editorState = ref<EditorState>({ revision: 0, regions: [] })
  const loadState = ref<RegionLoadState>('idle')
  const saveState = ref<RegionSaveState>('idle')
  const uploadState = ref<TemplateUploadState>('idle')
  const assignmentState = ref<TemplateAssignmentState>('idle')
  const errorMessage = ref('')
  const scoringConfigured = ref(false)
  const editorReady = ref(false)
  const editingConfirmed = ref(false)
  const autoProposalState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const autoProposalMessage = ref('')
  const editorEpoch = ref(0)
  let autoProposalController: AbortController | null = null
  let generation = 0
  let savedRevision = 0
  let saveTimer: ReturnType<typeof setTimeout> | undefined
  let saveInFlight: Promise<void> | null = null

  const readOnly = computed(() => workspace.value?.template_ready === true && !editingConfirmed.value)
  const snapshotPending = computed(() => workspace.value?.template.regions_snapshot_pending === true)
  const draftChoiceRequired = computed(() => workspace.value?.draft.status === 'compatible'
    && !editorReady.value)
  const hasUnsavedWork = computed(() => uploadState.value === 'uploading'
    || assignmentState.value === 'saving'
    || (editorReady.value && !readOnly.value && editorState.value.revision > savedRevision))
  const missingQuestionIds = computed(() => {
    const bound = new Set(editorState.value.regions.map((region) => region.mapped_question_id))
    const missing = (workspace.value?.automatic_candidates ?? []).filter((id) =>
      !bound.has(id) && !bound.has(id.match(/^Q\d+/)?.[0] ?? id))
    if (!bound.has('__student_name__')) missing.push('__student_name__')
    return missing
  })
  const canAutoPropose = computed(() => editorReady.value && !readOnly.value
    && scoringConfigured.value && uploadState.value === 'idle' && assignmentState.value !== 'saving'
    && !['conflict', 'error', 'saving'].includes(saveState.value))

  function cancelAutoProposal(): void {
    autoProposalController?.abort()
    autoProposalController = null
    if (autoProposalState.value === 'loading') {
      autoProposalState.value = 'idle'
      autoProposalMessage.value = '已取消自动框题，可继续手动框选。'
    }
  }

  async function autoPropose(): Promise<void> {
    const id = sessionId.value
    const current = workspace.value
    if (id === null || current === null || !canAutoPropose.value || autoProposalState.value === 'loading') return
    const controller = new AbortController()
    autoProposalController = controller
    const requestGeneration = generation
    const revision = editorState.value.revision
    const fingerprint = current.template.template_fingerprint
    autoProposalState.value = 'loading'
    autoProposalMessage.value = ''
    try {
      const result = await fetchRegionAutoProposal(id, controller.signal)
      if (controller.signal.aborted || requestGeneration !== generation || sessionId.value !== id
        || editorState.value.revision !== revision) return
      if (result.template_fingerprint !== fingerprint
        || workspace.value?.template.template_fingerprint !== fingerprint) {
        autoProposalState.value = 'error'
        autoProposalMessage.value = '样卷已变化，已丢弃自动框题结果，请重新读取工作区。'
        return
      }
      const questionIds = new Set(result.regions.map((region) => region.mapped_question_id)
        .filter((value) => value !== null && value !== '__student_name__'))
      if (questionIds.size === 0) throw new Error('No question anchors')
      autoProposalState.value = 'ready'
      const hasName = result.regions.some((region) => region.mapped_question_id === '__student_name__')
      autoProposalMessage.value = `已自动框出 ${questionIds.size} 题${hasName ? '和姓名区' : ''}；自动框按整行范围，请检查后完成。`
      // Reuse draft autosave; remount the established editor for this external replacement.
      updateEditor({ revision: revision + 1, active_page: 'front', regions: result.regions })
      editorEpoch.value += 1
      workspace.value = { ...current, issues: [] }
      await flushDraft()
    } catch {
      if (controller.signal.aborted || requestGeneration !== generation || sessionId.value !== id) return
      autoProposalState.value = 'error'
      autoProposalMessage.value = '未能自动框题，请手动框选，或点击“重新自动框题”重试。'
    } finally {
      if (autoProposalController === controller) autoProposalController = null
    }
  }

  function resetForSession(id: number): number {
    cancelAutoProposal()
    autoProposalState.value = 'idle'
    autoProposalMessage.value = ''
    clearTimeout(saveTimer)
    saveTimer = undefined
    generation += 1
    sessionId.value = id
    workspace.value = null
    editorState.value = { revision: 0, regions: [] }
    loadState.value = 'loading'
    saveState.value = 'idle'
    uploadState.value = 'idle'
    assignmentState.value = 'idle'
    errorMessage.value = ''
    scoringConfigured.value = false
    editorReady.value = false
    editingConfirmed.value = false
    savedRevision = 0
    return generation
  }

  function applyWorkspace(value: RegionWorkspace): void {
    workspace.value = value
    editingConfirmed.value = false
    const blockedDraft = ['compatible', 'incompatible', 'corrupt'].includes(value.draft.status)
    editorReady.value = !blockedDraft
    const regions = value.formal_regions
    savedRevision = 0
    editorState.value = {
      revision: savedRevision,
      active_page: 'front',
      regions: structuredClone(regions),
    }
    loadState.value = 'ready'
  }

  async function load(id: number): Promise<void> {
    const requestGeneration = resetForSession(id)
    try {
      const readiness = await fetchRegionReadiness(id)
      if (requestGeneration !== generation || sessionId.value !== id) return
      scoringConfigured.value = readiness.scoring_configured
      if (!readiness.template_present) {
        loadState.value = 'ready'
        return
      }
      const response = await fetchRegionWorkspace(id)
      if (requestGeneration === generation && sessionId.value === id) {
        applyWorkspace(response)
        if (response.draft.status === 'missing' && response.formal_regions.length === 0
          && !response.template_ready) await autoPropose()
      }
    } catch {
      if (requestGeneration === generation && sessionId.value === id) {
        loadState.value = 'error'
        errorMessage.value = '样卷工作区暂时无法读取，当前数据没有改变。'
      }
    }
  }

  function updateEditor(value: EditorState): void {
    if (!editorReady.value || readOnly.value) return
    if (autoProposalState.value === 'loading') cancelAutoProposal()
    editorState.value = structuredClone(value)
    // A conflict pauses writes, but must never discard the teacher's next edit.
    if (saveState.value === 'conflict') return
    saveState.value = saveInFlight ? 'saving' : 'idle'
    clearTimeout(saveTimer)
    saveTimer = setTimeout(() => { void flushDraft() }, 500)
  }

  async function flushDraft(): Promise<void> {
    clearTimeout(saveTimer)
    saveTimer = undefined
    if (saveInFlight !== null) {
      await saveInFlight
      return flushDraft()
    }
    const id = sessionId.value
    const current = workspace.value
    if (id === null || current === null || readOnly.value
      || editorState.value.revision <= savedRevision || saveState.value === 'conflict') return
    const requestGeneration = generation
    const sent = structuredClone(toRaw(editorState.value))
    saveState.value = 'saving'
    errorMessage.value = ''
    saveInFlight = (async () => {
      try {
        const response = await saveRegionDraft(id, {
          revision: sent.revision,
          regions: sent.regions as Region[],
          expected_template_fingerprint: current.template.template_fingerprint,
          expected_revision: savedRevision,
        })
        if (requestGeneration !== generation || sessionId.value !== id) return
        savedRevision = response.draft?.revision ?? sent.revision
        if (workspace.value !== null) {
          workspace.value = { ...workspace.value, draft: {
            status: 'compatible', revision: savedRevision, regions: response.draft?.regions ?? sent.regions as Region[],
          } }
        }
        saveState.value = editorState.value.revision > savedRevision ? 'idle' : 'saved'
        errorMessage.value = ''
      } catch (error) {
        if (requestGeneration !== generation || sessionId.value !== id) return
        saveState.value = error instanceof ApiError && error.status === 409 ? 'conflict' : 'error'
        errorMessage.value = saveState.value === 'conflict'
          ? '服务器草稿已变化，当前画框尚未保存。请核对后读取服务器草稿。'
          : '草稿尚未保存成功，当前画框仍保留在本页。'
      } finally {
        saveInFlight = null
      }
    })()
    await saveInFlight
    // Completion must wait for edits made while the previous save was running.
    if (requestGeneration === generation && sessionId.value === id
      && editorState.value.revision > savedRevision
      && !['error', 'conflict'].includes(saveState.value)) await flushDraft()
  }

  async function upload(file: File, firstPageRole: PageRole): Promise<void> {
    const id = sessionId.value
    if (id === null || !scoringConfigured.value || uploadState.value === 'uploading') return
    cancelAutoProposal()
    uploadState.value = 'uploading'
    errorMessage.value = ''
    try {
      await uploadTemplate(id, file, firstPageRole)
      uploadState.value = 'idle'
      await load(id)
    } catch (error) {
      const ambiguous = isAmbiguousWriteError(error)
        || (error instanceof ApiError && error.kind === 'server')
      await load(id)
      uploadState.value = 'error'
      errorMessage.value = ambiguous
        ? '上传结果尚未确认，页面已刷新，请核对当前样卷后再决定是否重新上传。'
        : '样卷没有上传成功，原有样卷没有改变。'
    }
  }

  async function assignFirstPageRole(firstPageRole: PageRole): Promise<void> {
    const id = sessionId.value
    const current = workspace.value
    if (id === null || current === null || assignmentState.value === 'saving'
      || uploadState.value === 'uploading') return
    await flushDraft()
    if (saveInFlight || ['error', 'conflict'].includes(saveState.value)) {
      errorMessage.value = saveInFlight
        ? '草稿仍在保存，请稍后再交换当前样卷正反面。'
        : '请先解决草稿保存问题，再交换当前样卷正反面。'
      return
    }
    const previousActivePage = editorState.value.active_page ?? 'front'
    cancelAutoProposal()
    assignmentState.value = 'saving'
    errorMessage.value = ''
    try {
      const result = await assignTemplatePageRole(
        id,
        firstPageRole,
        current.template.template_fingerprint,
      )
      if (result.draft_sync_pending) {
        assignmentState.value = 'error'
        errorMessage.value = '正反面已经交换，但草稿同步尚未完成。请再次点击“交换当前正反面”完成恢复。'
        return
      }
      const roleChangedForClient = (
        result.template.first_page_role !== current.template.first_page_role
      )
      await load(id)
      if (loadState.value !== 'ready' || workspace.value === null) {
        assignmentState.value = 'error'
        errorMessage.value = '正反面已经更新，请重新读取页面查看结果。'
        return
      }
      if (workspace.value.draft.status === 'compatible') continueDraft()
      if (roleChangedForClient && editorReady.value) {
        showPage(previousActivePage === 'front' ? 'back' : 'front')
      }
      assignmentState.value = 'idle'
      errorMessage.value = ''
    } catch (error) {
      assignmentState.value = 'error'
      errorMessage.value = isAmbiguousWriteError(error)
        ? '正反面交换结果尚未确认；再次点击同一按钮会安全核对，不会重复翻转。'
        : error instanceof ApiError && error.code === 'template_page_assignment_draft_conflict'
          ? '现有草稿与样卷不一致，请先处理旧草稿，再交换当前样卷正反面。'
          : error instanceof ApiError && error.code === 'template_page_assignment_unsupported'
            ? '这份旧式样卷不能直接交换，请重新上传 PDF 并指定第一页对应关系。'
            : error instanceof ApiError && error.code === 'template_page_assignment_changed'
              ? '样卷已被其他操作更新。系统没有重复写入，请重新读取页面后再决定是否交换。'
              : error instanceof ApiError && error.code === 'answer_region_lock_timeout'
                ? '当前样卷正在被另一项操作使用。系统没有重复写入，请稍后再试。'
                : '当前样卷正反面没有更新，系统没有自动重试。请稍后再试。'
    }
  }

  async function discardDraft(): Promise<void> {
    if (sessionId.value === null) return
    const id = sessionId.value
    await discardRegionDraft(id)
    await load(id)
  }

  function continueDraft(): void {
    const current = workspace.value
    if (current?.draft.status !== 'compatible') return
    savedRevision = current.draft.revision
    editorState.value = { revision: savedRevision, active_page: 'front',
      regions: structuredClone(toRaw(current.draft.regions)) }
    editorReady.value = true
    editingConfirmed.value = current.template_ready
    saveState.value = 'saved'
    errorMessage.value = ''
  }

  async function restartFromFormal(): Promise<void> {
    await discardDraft()
  }

  async function startEditingConfirmed(): Promise<void> {
    const current = workspace.value
    if (!current?.template_ready) return
    editingConfirmed.value = true
    editorReady.value = true
    savedRevision = 0
    editorState.value = { revision: 1, active_page: 'front', regions:
      structuredClone(toRaw(current.formal_regions)).map((region) => ({
        ...region, is_confirmed: false,
      })) }
    await flushDraft()
  }

  function showPage(page: PageRole): void {
    if (!editorReady.value) return
    editorState.value = { ...editorState.value, active_page: page }
  }

  async function commit(): Promise<RegionCommitResponse | null> {
    const id = sessionId.value
    const current = workspace.value
    if (id === null || current === null || saveState.value === 'conflict') return null
    cancelAutoProposal()
    await flushDraft()
    if (['error', 'conflict'].includes(saveState.value)) return null
    let result: RegionCommitResponse
    try {
      result = await commitRegions(id, {
        regions: editorState.value.regions as Region[],
        image_sizes: {
          front: [current.template.pages.front.width, current.template.pages.front.height],
          back: [current.template.pages.back.width, current.template.pages.back.height],
        },
        template_matches: true,
        expected_template_fingerprint: current.template.template_fingerprint,
      })
    } catch (error) {
      errorMessage.value = error instanceof ApiError && error.code === 'answer_region_lock_timeout'
        ? '当前考试正在被另一项操作使用，请稍后重试完成标定。'
        : '题框暂时无法确认，草稿仍已保留，请稍后重试。'
      return null
    }
    if (result.committed) await load(id)
    else {
      workspace.value = { ...current, issues: result.issues }
      editorState.value = { ...editorState.value, drawer_open: true }
    }
    return result
  }

  async function retrySnapshot(): Promise<void> {
    if (sessionId.value === null || workspace.value === null) return
    const id = sessionId.value
    await retryRegionSnapshot(id, workspace.value.template.template_fingerprint)
    await load(id)
  }

  return { sessionId, workspace, editorState, loadState, saveState, uploadState,
    autoProposalState, autoProposalMessage, editorEpoch, missingQuestionIds, canAutoPropose,
    autoPropose, cancelAutoProposal,
    assignmentState,
    errorMessage, scoringConfigured, editorReady, readOnly,
    snapshotPending, draftChoiceRequired, hasUnsavedWork, load, updateEditor,
    flushDraft, upload, assignFirstPageRole, discardDraft, continueDraft,
    restartFromFormal, startEditingConfirmed, showPage, commit, retrySnapshot }
})
