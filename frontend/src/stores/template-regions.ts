import { computed, ref, shallowRef, toRaw } from 'vue'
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
  type UploadPageRole,
} from '../api/template-regions'
import type { EditorState } from '../components/template-regions/TemplateRegionEditor.vue'

export type RegionLoadState = 'idle' | 'loading' | 'ready' | 'error'
export type RegionSaveState = 'idle' | 'saving' | 'saved' | 'conflict' | 'error'
export type TemplateUploadState = 'idle' | 'uploading' | 'needs-page-role' | 'error'
export type TemplateAssignmentState = 'idle' | 'saving' | 'error'

export const useTemplateRegionStore = defineStore('template-regions', () => {
  const sessionId = ref<number | null>(null)
  const workspace = ref<RegionWorkspace | null>(null)
  const editorState = shallowRef<EditorState>({ revision: 0, regions: [] })
  const loadState = ref<RegionLoadState>('idle')
  const saveState = ref<RegionSaveState>('idle')
  const uploadState = ref<TemplateUploadState>('idle')
  const uploadError = ref('')
  const assignmentState = ref<TemplateAssignmentState>('idle')
  const assignmentRetry = ref<{ role: PageRole; fingerprint: string; activePage: PageRole } | null>(null)
  const errorMessage = ref('')
  const scoringConfigured = ref(false)
  const editorReady = ref(false)
  const editingConfirmed = ref(false)
  const autoProposalState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const autoProposalMessage = ref('')
  const editorEpoch = ref(0)
  const savedRevision = ref(0)
  let autoProposalController: AbortController | null = null
  let generation = 0
  let saveTimer: ReturnType<typeof setTimeout> | undefined
  let saveInFlight: Promise<void> | null = null

  const templateReady = computed(() => workspace.value?.template_ready === true)
  const snapshotPending = computed(() => workspace.value?.template.regions_snapshot_pending === true)
  const draftSyncPending = computed(() => workspace.value?.draft.status === 'swap_pending')
  const assignmentNeedsRetry = computed(() => draftSyncPending.value || assignmentRetry.value !== null)
  const readOnly = computed(() => snapshotPending.value || (templateReady.value && !editingConfirmed.value))
  const assignmentBusy = computed(() => assignmentState.value === 'saving' || assignmentNeedsRetry.value)
  const hasBindingIssues = computed(() => workspace.value?.issues.some((issue) =>
    issue.code === 'unknown_question_id' || issue.code === 'question_catalog_invalid') ?? false)
  const draftChoiceRequired = computed(() => workspace.value?.draft.status === 'compatible'
    && !editorReady.value)
  const hasUnsavedEdits = computed(() => editorReady.value
    && editorState.value.revision > savedRevision.value)
  const hasUnsavedWork = computed(() => uploadState.value === 'uploading'
    || assignmentState.value === 'saving'
    || hasUnsavedEdits.value)
  const missingQuestionIds = computed(() => {
    const bound = new Set(editorState.value.regions.map((region) => region.mapped_question_id))
    const missing = (workspace.value?.automatic_candidates ?? []).filter((id) =>
      !bound.has(id) && !bound.has(id.match(/^Q\d+/)?.[0] ?? id))
    if (!bound.has('__student_name__')) missing.push('__student_name__')
    return missing
  })
  const canAutoPropose = computed(() => editorReady.value && !readOnly.value
    && scoringConfigured.value && uploadState.value !== 'uploading' && !assignmentBusy.value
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
      autoProposalMessage.value = `已自动框出 ${questionIds.size} 题${hasName ? '和姓名区' : ''}。`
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
    uploadError.value = ''
    assignmentState.value = 'idle'
    assignmentRetry.value = null
    errorMessage.value = ''
    scoringConfigured.value = false
    editorReady.value = false
    editingConfirmed.value = false
    savedRevision.value = 0
    return generation
  }

  function applyWorkspace(value: RegionWorkspace): void {
    workspace.value = value
    editingConfirmed.value = false
    editorReady.value = value.template.regions_snapshot_pending || value.draft.status === 'missing'
    const regions = value.formal_regions
    savedRevision.value = 0
    editorState.value = {
      revision: 0,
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
    if (!editorReady.value || readOnly.value || assignmentBusy.value) return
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
    if (id === null || current === null || readOnly.value || assignmentNeedsRetry.value
      || editorState.value.revision <= savedRevision.value || saveState.value === 'conflict') return
    const requestGeneration = generation
    const sent = editorState.value
    saveState.value = 'saving'
    errorMessage.value = ''
    saveInFlight = (async () => {
      try {
        const response = await saveRegionDraft(id, {
          revision: sent.revision,
          regions: sent.regions as Region[],
          expected_template_fingerprint: current.template.template_fingerprint,
          expected_revision: savedRevision.value,
        })
        if (requestGeneration !== generation || sessionId.value !== id) return
        if (response.status !== 'compatible' || response.draft === null) throw new Error('Draft save not confirmed')
        savedRevision.value = response.draft.revision
        if (workspace.value !== null) {
          const existingIssues = workspace.value.issues
          const issues = [...response.issues, ...existingIssues.filter((issue) =>
            issue.code !== 'unknown_question_id' && issue.code !== 'question_catalog_invalid')]
          workspace.value = {
            ...workspace.value,
            draft: { status: 'compatible', revision: savedRevision.value, regions: response.draft.regions, needs_template_check: false },
            issues: JSON.stringify(issues) === JSON.stringify(existingIssues) ? existingIssues : issues,
          }
        }
        saveState.value = hasUnsavedEdits.value ? 'idle' : 'saved'
        errorMessage.value = ''
      } catch (error) {
        if (requestGeneration !== generation || sessionId.value !== id) return
        if (error instanceof ApiError && error.code === 'region_snapshot_pending') {
          workspace.value = { ...current, template_ready: false,
            template: { ...current.template, regions_snapshot_pending: true } }
          saveState.value = 'idle'
          return
        }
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
      && hasUnsavedEdits.value && !snapshotPending.value
      && !['error', 'conflict'].includes(saveState.value)) await flushDraft()
  }

  function clearUploadFeedback(): void {
    if (uploadState.value === 'uploading') return
    uploadState.value = 'idle'
    uploadError.value = ''
  }

  async function upload(file: File, firstPageRole: UploadPageRole): Promise<void> {
    const id = sessionId.value
    if (id === null || !scoringConfigured.value || uploadState.value === 'uploading'
      || assignmentBusy.value || snapshotPending.value) return
    const requestGeneration = generation
    cancelAutoProposal()
    uploadState.value = 'uploading'
    uploadError.value = ''
    try {
      await uploadTemplate(id, file, firstPageRole)
      if (requestGeneration !== generation) return
      uploadState.value = 'idle'
      await load(id)
    } catch (error) {
      if (requestGeneration !== generation) return
      if (error instanceof ApiError && error.code === 'template_page_role_required') {
        uploadState.value = 'needs-page-role'
        return
      }
      const ambiguous = isAmbiguousWriteError(error)
        || (error instanceof ApiError && error.kind === 'server')
      if (ambiguous) {
        await load(id)
        if (generation !== requestGeneration + 1) return
      }
      uploadState.value = 'error'
      uploadError.value = ambiguous
        ? '上传结果尚未确认，页面已刷新，请核对当前样卷后再决定是否重新上传。'
        : '样卷上传失败，请检查所选 PDF 后重试。'
    }
  }

  async function assignFirstPageRole(): Promise<void> {
    const id = sessionId.value
    const current = workspace.value
    if (id === null || current === null || assignmentState.value === 'saving'
      || uploadState.value === 'uploading' || snapshotPending.value) return
    const requestGeneration = generation
    const pending = assignmentNeedsRetry.value
    const firstPageRole = current.template.first_page_role
    const request = assignmentRetry.value ?? {
      role: draftSyncPending.value ? firstPageRole : firstPageRole === 'front' ? 'back' : 'front',
      fingerprint: current.template.template_fingerprint,
      activePage: editorState.value.active_page ?? 'front',
    }
    assignmentState.value = 'saving'
    let sentAssignment = false
    try {
      cancelAutoProposal()
      if (!pending && editorReady.value && current.draft.needs_template_check
          && editorState.value.revision === savedRevision.value) {
        editorState.value = { ...editorState.value, revision: savedRevision.value + 1 }
      }
      await flushDraft()
      if (requestGeneration !== generation) return
      if (snapshotPending.value || saveInFlight || ['error', 'conflict'].includes(saveState.value)) {
        assignmentState.value = 'error'
        return
      }
      errorMessage.value = ''
      sentAssignment = true
      const result = await assignTemplatePageRole(
        id,
        request.role,
        request.fingerprint,
      )
      if (requestGeneration !== generation) return
      if (result.draft_sync_pending) {
        assignmentRetry.value = request
        assignmentState.value = 'error'
        workspace.value = { ...current, template: result.template, template_ready: false,
          draft: { status: 'swap_pending', revision: savedRevision.value, regions: [], needs_template_check: false } }
        editorReady.value = false
        saveState.value = 'idle'
        return
      }
      const roleChangedForClient = !draftSyncPending.value
        ? result.template.first_page_role !== firstPageRole
        : assignmentRetry.value !== null
      await load(id)
      if (sessionId.value !== id) return
      if (loadState.value !== 'ready' || workspace.value === null) {
        assignmentState.value = 'error'
        errorMessage.value = '正反面已经更新，请重新读取页面查看结果。'
        return
      }
      if (workspace.value.draft.status === 'compatible' && !workspace.value.draft.needs_template_check) continueDraft()
      if (roleChangedForClient && editorReady.value) {
        showPage(request.activePage === 'front' ? 'back' : 'front')
      }
      assignmentState.value = 'idle'
      errorMessage.value = ''
    } catch (error) {
      if (requestGeneration !== generation) return
      assignmentState.value = 'error'
      if (!sentAssignment) {
        errorMessage.value = '草稿尚未保存，请保存草稿后再交换正反面。'
        saveState.value = 'error'
        return
      }
      if (error instanceof ApiError && error.code === 'template_page_assignment_changed') {
        await load(id)
        if (generation === requestGeneration + 1 && loadState.value === 'ready') {
          errorMessage.value = '样卷已更新。页面已读取当前样卷，请核对页序后继续。'
        }
        return
      }
      if (error instanceof ApiError && error.code === 'region_snapshot_pending') {
        assignmentRetry.value = null
        await checkConfirmationResult(id, requestGeneration, editorState.value.revision)
        return
      }
      const lockBusy = error instanceof ApiError && error.code === 'answer_region_lock_timeout'
      const ambiguous = writeResultUnknown(error)
      if (ambiguous) assignmentRetry.value = request
      else if (!lockBusy) assignmentRetry.value = null
      errorMessage.value = ambiguous
        ? '正反面交换结果待核对。请继续核对页序。'
        : error instanceof ApiError && error.code === 'template_page_assignment_draft_conflict'
          ? current.draft.needs_template_check
            ? '请先继续上次草稿并核对题框位置，再交换正反面。'
            : '请先处理旧草稿，再交换正反面。'
          : error instanceof ApiError && error.code === 'template_page_assignment_unsupported'
            ? '这份旧式样卷不能直接交换，请重新上传 PDF 并指定第一页对应关系。'
            : lockBusy
              ? '当前样卷正在被另一项操作使用，请稍后再试。'
              : '当前样卷正反面没有更新，请稍后再试。'
    }
  }

  async function discardDraft(): Promise<void> {
    if (sessionId.value === null || assignmentBusy.value || snapshotPending.value) return
    const id = sessionId.value
    try {
      await discardRegionDraft(id)
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'region_snapshot_pending') throw error
    }
    await load(id)
  }

  function continueDraft(): void {
    const current = workspace.value
    if (current?.draft.status !== 'compatible' || assignmentBusy.value || snapshotPending.value) return
    savedRevision.value = current.draft.revision
    editorState.value = { revision: savedRevision.value, active_page: 'front',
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
    if (!current?.template_ready || assignmentBusy.value) return
    editingConfirmed.value = true
    editorReady.value = true
    savedRevision.value = 0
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
    if (id === null || current === null || readOnly.value || assignmentBusy.value
      || saveState.value === 'conflict') return null
    const requestGeneration = generation
    cancelAutoProposal()
    await flushDraft()
    if (requestGeneration !== generation || snapshotPending.value || ['error', 'conflict'].includes(saveState.value)
      || hasBindingIssues.value) return null
    const confirmedRevision = editorState.value.revision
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
        expected_draft_revision: savedRevision.value,
      })
    } catch (error) {
      if (requestGeneration !== generation) return null
      const snapshotIsPending = error instanceof ApiError && error.code === 'region_snapshot_pending'
      if (error instanceof ApiError && error.code === 'region_draft_revision_conflict') {
        saveState.value = 'conflict'
        errorMessage.value = '服务器已保存另一版草稿。请读取服务器草稿后再确认。'
      } else if (snapshotIsPending || writeResultUnknown(error)) {
        await checkConfirmationResult(id, requestGeneration, confirmedRevision)
      } else {
        errorMessage.value = error instanceof ApiError && error.code === 'answer_region_lock_timeout'
          ? '当前考试正在被另一项操作使用，请稍后重试完成标定。'
          : '题框暂时无法确认，草稿仍已保留，请稍后重试。'
      }
      return null
    }
    if (requestGeneration !== generation) return null
    if (result.committed) await load(id)
    else {
      workspace.value = { ...current, issues: result.issues }
      editorState.value = { ...editorState.value, drawer_open: true }
    }
    return result
  }

  function writeResultUnknown(error: unknown): boolean {
    return isAmbiguousWriteError(error) || (error instanceof ApiError
      && (error.kind === 'server' || error.kind === 'contract')
      && error.code !== 'answer_region_lock_timeout')
  }

  async function checkConfirmationResult(id: number, requestGeneration: number, revision: number): Promise<void> {
    try {
      const current = await fetchRegionWorkspace(id)
      if (requestGeneration !== generation) return
      if (editorState.value.revision === revision
          && (current.template.regions_snapshot_pending
            || (current.template_ready && current.draft.status === 'missing'))) {
        applyWorkspace(current)
        saveState.value = 'idle'
        errorMessage.value = current.template.regions_snapshot_pending
          ? '已读到上次确认的正式题框，请补写确认快照。' : ''
        return
      }
      errorMessage.value = '请核对当前题框后继续。已保存的草稿可再次读取。'
    } catch {
      if (requestGeneration === generation) {
        errorMessage.value = '确认结果待核对。请重新读取服务器草稿。'
      }
    }
  }

  async function retrySnapshot(): Promise<boolean> {
    const id = sessionId.value
    const previous = workspace.value
    if (id === null || previous === null || !snapshotPending.value) return false
    const requestGeneration = generation
    const fingerprint = previous.template.template_fingerprint
    try {
      const result = await retryRegionSnapshot(id, fingerprint)
      if (requestGeneration !== generation) return false
      if (result.snapshot_pending) {
        errorMessage.value = '确认快照仍待补写，请稍后重试。'
        return false
      }
      if (hasUnsavedEdits.value) {
        const current = await fetchRegionWorkspace(id)
        if (requestGeneration !== generation) return false
        if (current.template.template_fingerprint !== fingerprint) {
          saveState.value = 'conflict'
          errorMessage.value = '样卷已变化。当前修改仍在本页，请核对服务器草稿。'
          return false
        }
        workspace.value = current
        if (current.template.regions_snapshot_pending) return false
        editingConfirmed.value = current.template_ready
        if (current.draft.status === 'missing') savedRevision.value = 0
        else if (current.draft.status !== 'compatible' || current.draft.revision !== savedRevision.value) {
          saveState.value = 'conflict'
          errorMessage.value = '服务器另有草稿。当前修改仍在本页，请核对两份题框。'
          return false
        }
        await flushDraft()
        if (!result.committed && saveState.value === 'saved') {
          errorMessage.value = '上一次确认已失效。本页草稿已保存，请按当前评分依据检查后再确认。'
        }
        return false
      }
      await load(id)
      if (sessionId.value !== id) return false
      if (snapshotPending.value) errorMessage.value = '确认快照仍待补写，请稍后重试。'
      else if (!result.committed && loadState.value === 'ready') {
        errorMessage.value = '上一次确认已失效，请按当前评分依据检查题框。'
      }
      return result.committed && templateReady.value && !draftChoiceRequired.value
    } catch {
      if (sessionId.value === id) errorMessage.value = '暂时无法确认快照状态，请稍后重试。'
    }
    return false
  }

  return { sessionId, workspace, editorState, loadState, saveState, uploadState, uploadError,
    autoProposalState, autoProposalMessage, editorEpoch, missingQuestionIds, canAutoPropose,
    autoPropose, cancelAutoProposal,
    assignmentState,
    errorMessage, scoringConfigured, editorReady, readOnly, templateReady, hasBindingIssues,
    snapshotPending, draftSyncPending, assignmentNeedsRetry, assignmentBusy,
    draftChoiceRequired, hasUnsavedEdits, hasUnsavedWork, load, updateEditor,
    flushDraft, upload, clearUploadFeedback, assignFirstPageRole, discardDraft, continueDraft,
    restartFromFormal, startEditingConfirmed, showPage, commit, retrySnapshot }
})
