import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type {
  ConfigEditorCommand,
  ConfigEditorResponse,
  ConfigEditorSaveRequest,
  ConfigEditorSaveResponse,
  ConfigSource,
} from '../../../api/config-workspace'
import { ApiError } from '../../../api/errors'
import type { JobResponse } from '../../../api/jobs'
import type { RegionReadiness } from '../../../api/template-regions'
import { CONFIG_WORKSPACE_STORAGE_KEY, useConfigWorkspaceStore } from '../../../stores/config-workspace'
import { useJobStore } from '../../../stores/jobs'
import { useSessionStore } from '../../../stores/session'
import SessionConfigView from '../../../views/SessionConfigView.vue'
import { prepare, resolveSuggestion, targets } from '../score-assist/model'
import { buildDraft } from '../score-assist/draft'
import { taskDetail } from '../../shell/task-center-format'

function editor(answer = '旧答案', revision = 'a'): ConfigEditorResponse {
  return {
    session_id: 7, configured: true, revision: revision.repeat(64), total_score: 100,
    source: null, issues: [], rows: [{
      row_id: 'row-q12-p1-s1', question_id: 'Q12', part_id: 'P1', step_id: 'S1',
      part_label: '第 1 问', question_type: 'proof', core_goal: '证明', score: 100,
      standard_answer: answer, accepted_answers: [], match_rule: '按要素',
      answer_only_max_score: null, require_final_answer: true, required_elements: [],
      deduction_rules: [], part_deduction_rules: [], final_answer_rule: '',
    }],
  }
}

function saved(answer = '服务器权威答案', mappingStatus: ConfigEditorSaveResponse['save_result']['mapping_status'] = 'refreshed'): ConfigEditorSaveResponse {
  return {
    ...editor(answer, 'b'),
    save_result: { config_saved: true, mapping_status: mappingStatus, mapping_message: 'ignored' },
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}

async function settle(): Promise<void> {
  await Promise.resolve(); await nextTick(); await Promise.resolve(); await nextTick()
}

async function mountView(options: {
  saver: (sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>
  loader?: (sessionId: number, signal?: AbortSignal, evidenceOperationId?: string) => Promise<ConfigEditorResponse>
  readinessLoader?: (sessionId: number) => Promise<RegionReadiness>
  generator?: (sessionId: number, request: unknown) => Promise<JobResponse>
  initialEditor?: ConfigEditorResponse
  originalScores?: boolean
  persistedWorkspace?: string
}) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/sessions', component: SessionConfigView }] })
  await router.push('/sessions')
  const pinia = createPinia()
  setActivePinia(pinia)
  const sessions = useSessionStore(pinia)
  sessions.$patch({
    sessions: [{ id: 7, name: '七年级数学', status: 'created', is_deleted: false,
      kind: options.originalScores ? 'zhixue_import' : 'scan',
      deleted_at: null, created_at: null, updated_at: null }],
    selectedSessionId: 7, loadState: 'ready',
  })
  const workspace = useConfigWorkspaceStore(pinia)
  workspace.selectSession(7)
  const workspaceSource = { session_id: 7, source_id: 'e'.repeat(32), source_revision: 'f'.repeat(64),
    safe_filename: '数学卷.pdf', suffix: '.pdf', size_bytes: 12, sha256_prefix: 'c'.repeat(12),
    parse_state: 'ready', questions: [{ question_id: 'Q12', question_type: 'proof',
      question_preview: '证明题', answer_preview: '', answer_present: false, needs_review: false,
      local_answer_trusted: false, has_question_asset: false, has_answer_asset: false }] } satisfies ConfigSource
  workspace.setSource(workspaceSource)
  workspace.setEditor(options.initialEditor ?? editor())
  if (options.persistedWorkspace !== undefined) {
    localStorage.setItem(CONFIG_WORKSPACE_STORAGE_KEY, options.persistedWorkspace)
    await workspace.hydrateSafeIndex([7], 7, {
      loadActiveSource: async () => workspaceSource,
      loadSource: async () => workspaceSource,
      loadEditor: options.loader,
    }, false)
    await workspace.hydrateSafeIndex([7], 7, {
      loadActiveSource: async () => workspaceSource,
      loadSource: async () => workspaceSource,
      loadEditor: options.loader,
    })
  }
  const host = document.createElement('div')
  document.body.append(host)
  function mount() {
    const app = createApp(SessionConfigView, { editorSaver: options.saver, editorLoader: options.loader,
      generationSubmitter: options.generator, templateReadinessLoader: options.readinessLoader })
    app.use(pinia)
    app.use(router)
    app.mount(host)
    return () => app.unmount()
  }
  const unmount = mount()
  await nextTick()
  return { host, workspace, mount, unmount, jobs: useJobStore(pinia) }
}

describe('ConfigSaveResult', () => {

  it('keeps an answer typed during conflict reload before the field loses focus', async () => {
    const pending = deferred<ConfigEditorResponse>()
    const loader = vi.fn(() => pending.promise)
    const conflict = new ApiError({ kind: 'conflict', status: 409,
      code: 'config_revision_conflict', message: 'conflict', details: {}, requestId: 'safe', retryable: false })
    const saver = vi.fn(async () => { throw conflict })
    const initial = editor()
    const system = String.raw`\begin{cases} y=2 \\ x=1 \end{cases}`
    const duplicate = system.replace(/=/g, '＝')
    initial.rows[0]!.accepted_answers = [system, duplicate, initial.rows[0]!.standard_answer!]
    const mounted = await mountView({ saver, loader, initialEditor: initial })
    const score = mounted.host.querySelector<HTMLInputElement>('.rubric-unit-card__score')!
    expect(score.type).toBe('text')
    expect(score.inputMode).toBe('decimal')
    score.focus()
    expect(score.dispatchEvent(new WheelEvent('wheel', { deltaY: 120, bubbles: true, cancelable: true }))).toBe(true)
    expect(mounted.workspace.editorEdits).toEqual([])
    score.value = '10x'
    score.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(score.getAttribute('aria-invalid')).toBe('true')
    expect(mounted.workspace.effectiveTotalScore).toBe(100)
    score.value = '100.5'
    score.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(mounted.workspace.effectiveTotalScore).toBe(100.5)
    score.value = '100.0'
    score.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(mounted.workspace.editorEdits).toEqual([])
    expect(mounted.workspace.hasDirtyEditor).toBe(false)
    expect(mounted.host.textContent).not.toContain('有未保存修改')
    expect(mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.disabled).toBe(true)
    score.value = '101'
    score.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(mounted.workspace.effectiveQuestionScores.get('Q12')).toBe(101)
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    mounted.host.querySelector<HTMLButtonElement>('button[name="重新加载最新版本"]')!.click()
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="确认丢弃并重新加载"]')!.click()
    await settle()
    expect(loader).toHaveBeenCalledExactlyOnceWith(7)

    mounted.host.querySelector<HTMLButtonElement>('.rubric-part__reference')!.click()
    await nextTick()
    const alternatives = [...mounted.host.querySelectorAll('.rubric-detail__rules > div')]
      .find(section => section.querySelector('dt')?.textContent === '等价答案')!
    await vi.waitFor(() => expect(alternatives.querySelectorAll('.katex')).toHaveLength(1))
    expect(alternatives.querySelector('.katex .mopen')?.textContent).toContain('{')
    mounted.host.querySelector<HTMLButtonElement>('button[aria-label="编辑参考解答与小问规则"]')!.click()
    await nextTick()
    const alternativesInput = mounted.host.querySelector<HTMLTextAreaElement>('[data-edit-field="accepted_answers"]')!
    expect(alternativesInput.value).toBe(system)
    alternativesInput.value = system.replace(' y=2 ', '\ny=2\n') + '\n' + duplicate
    alternativesInput.dispatchEvent(new Event('change', { bubbles: true }))
    expect(mounted.workspace.effectiveEditorRows[0]?.accepted_answers).toEqual([system])
    const answer = mounted.host.querySelector<HTMLTextAreaElement>('[aria-label="Q12 P1 S1 标准答案"]')!
    answer.focus()
    answer.value = '请求之后的新草稿'
    answer.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    expect(document.activeElement).toBe(answer)
    pending.resolve(editor('旧响应答案', 'c'))
    await settle()

    expect(saver).toHaveBeenCalledOnce()
    expect(loader).toHaveBeenCalledExactlyOnceWith(7)
    expect(mounted.workspace.hasDirtyEditor).toBe(true)
    expect(mounted.workspace.effectiveEditorRows[0]?.standard_answer).toBe('请求之后的新草稿')
    expect(answer.value).toBe('请求之后的新草稿')
    expect(mounted.workspace.editor?.rows[0]?.standard_answer).toBe('旧答案')
    mounted.unmount()
  })

  it('reconciles a lost save response against the authoritative editor before retry', async () => {
    // Imported exams skip scoring by default; this teacher explicitly opens
    // the existing criteria editor to change an answer.
    window.history.replaceState(null, '', '/sessions?stage=editor')
    const timeout = new ApiError({ kind: 'timeout', status: null, code: 'request_timeout',
      message: 'timeout', details: {}, requestId: 'safe', retryable: false })
    const unknown = editor()
    unknown.total_score = null
    Object.assign(unknown.rows[0]!, { score: null, question_max_score: null, part_max_score: null, question_type: 'choice' })
    const authoritative = { ...unknown, revision: 'b'.repeat(64), rows: unknown.rows.map(row => ({
      ...row, standard_answer: '本地答案' })) }
    const loader = vi.fn<() => Promise<ConfigEditorResponse>>()
      .mockRejectedValueOnce(timeout)
      .mockResolvedValueOnce(unknown)
      .mockResolvedValueOnce(authoritative)
    const saver = vi.fn(async () => { throw timeout })
    const mounted = await mountView({ saver, loader,
      initialEditor: unknown, originalScores: true })
    mounted.host.querySelector<HTMLButtonElement>('.rubric-unit-card__preview')!.click()
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[aria-label="编辑评分点与达成规则"]')!.click()
    await nextTick()
    const answer = mounted.host.querySelector<HTMLTextAreaElement>('[aria-label="Q12 P1 S1 标准答案"]')!
    answer.value = '本地答案'
    answer.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()

    expect(loader).toHaveBeenCalledExactlyOnceWith(7)
    expect(mounted.workspace.saveStatus).toBe('unknown')
    expect(mounted.workspace.effectiveEditorRows[0]?.standard_answer).toBe('本地答案')
    expect(mounted.workspace.selectSession(8, true)).toBe(false)
    expect(mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')?.disabled).toBe(true)
    const check = mounted.host.querySelector<HTMLButtonElement>('button[name="核对本次保存"]')!
    check.click()
    await settle()
    expect(mounted.host.textContent).toContain('尚未核对到本次保存结果')
    expect(mounted.workspace.hasDirtyEditor).toBe(true)
    expect(mounted.host.querySelector('button[name="继续本次保存"]')).not.toBeNull()
    check.click()
    await settle()

    expect(loader.mock.calls).toEqual([[7], [7], [7]])
    expect(saver).toHaveBeenCalledOnce()
    expect(mounted.workspace.hasDirtyEditor).toBe(false)
    expect(mounted.workspace.saveStatus).toBe('success')
    expect(mounted.workspace.editor?.rows[0]?.score).toBeNull()
    expect(mounted.workspace.effectiveTotalScore).toBeNull()
    expect(mounted.host.textContent).toContain('总分待确定')
    expect(mounted.host.textContent).not.toContain('本次修改未保存')
    mounted.unmount()

    window.history.replaceState(null, '', '/sessions')
    const conflict = new ApiError({ kind: 'conflict', status: 409,
      code: 'config_revision_conflict', message: 'conflict', details: {}, requestId: 'safe', retryable: false })
    const continuedSave = vi.fn<(sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>>()
      .mockRejectedValueOnce(timeout)
      .mockRejectedValueOnce(conflict)
    const continuedRead = vi.fn<() => Promise<ConfigEditorResponse>>()
      .mockResolvedValueOnce(editor())
      .mockResolvedValueOnce(editor('本地答案', 'b'))
    const noTemplate = vi.fn(async () => ({
      session_id: 7, scoring_configured: true, template_present: false, template_ready: false,
    }))
    const continued = await mountView({ saver: continuedSave, loader: continuedRead, readinessLoader: noTemplate })
    continued.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: '本地答案' })
    await settle()
    continued.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    expect(continuedSave).toHaveBeenCalledOnce()
    continued.host.querySelector<HTMLButtonElement>('button[name="继续本次保存"]')!.click()
    expect(continuedSave.mock.calls[1]).toEqual(continuedSave.mock.calls[0])
    expect(continued.workspace.selectSession(8, true)).toBe(false)
    expect(continued.workspace.hasDirtyEditor).toBe(true)
    await settle()
    expect(continuedRead.mock.calls).toEqual([[7], [7]])
    expect(continued.workspace.hasDirtyEditor).toBe(false)
    expect(continued.host.querySelector('.config-save-result')?.textContent).toContain('请准备样卷')
    continued.unmount()

    const customRule = editor()
    Object.assign(customRule.rows[0]!, { final_answer_rule: '原自定义写答规则', part_id: 'Q12' })
    const defaultRule = editor('旧答案', 'b')
    Object.assign(defaultRule.rows[0]!, { part_id: 'Q12',
      final_answer_rule: '一般解答题需要写出最终答或明确结论；未写答/结论不完整，酌情扣1分' })
    const resetRule = await mountView({ saver: vi.fn(async () => { throw timeout }),
      loader: vi.fn(async () => defaultRule), initialEditor: customRule })
    resetRule.workspace.updateEditor({ row_id: customRule.rows[0]!.row_id, final_answer_rule: '  ' })
    await settle()
    resetRule.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    expect(resetRule.workspace.hasDirtyEditor).toBe(false)
    expect(resetRule.workspace.editor?.rows[0]?.final_answer_rule).toBe(defaultRule.rows[0]?.final_answer_rule)
    resetRule.unmount()

    const operationId = 'test-scoring-save'
    const crossBankCommand: ConfigEditorCommand = {
      kind: 'replace_question_structure', question_id: 'Q12',
      parts: [{ part_id: 'P1', steps: [{ step_id: 'S1', score: 100, core_goal: '题库判定点' }] }],
      sync_evidence: { operation_id: operationId, evidence_version_id: 'test-version' },
    }
    const bankOnly = { ...editor(), evidence_save: { bank_saved: true, config_saved: false } }
    const crossBankLoader = vi.fn<() => Promise<ConfigEditorResponse>>()
      .mockResolvedValueOnce({ ...editor(), evidence_save: { bank_saved: true, config_saved: true } })
      .mockResolvedValueOnce({ ...editor('本场答案', 'b'), evidence_save: { bank_saved: true, config_saved: true } })
    const alreadyBound = await mountView({ saver: vi.fn(async () => { throw timeout }), loader: crossBankLoader })
    alreadyBound.workspace.addEditorCommand(crossBankCommand)
    await settle()
    alreadyBound.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    expect(alreadyBound.workspace.hasDirtyEditor).toBe(true)
    expect(alreadyBound.workspace.editor?.revision).toBe(editor().revision)
    expect(alreadyBound.host.querySelector('button[name="核对本次保存"]')).not.toBeNull()
    expect(alreadyBound.host.querySelector('button[name="继续保存本场评分依据"]')).toBeNull()
    alreadyBound.host.querySelector<HTMLButtonElement>('button[name="核对本次保存"]')!.click()
    await settle()
    expect(alreadyBound.workspace.editor?.revision).toBe('b'.repeat(64))
    expect(alreadyBound.workspace.hasDirtyEditor).toBe(false)
    alreadyBound.unmount()
    const partialSaveLoader = vi.fn(async () => bankOnly)
    const busy = new ApiError({ kind: 'conflict', status: 409, code: 'config_generation_in_progress',
      message: '当前考试有任务正在运行', details: { session_id: 7 }, requestId: 'test-busy', retryable: false })
    const crossBankSaver = vi.fn<(sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>>()
      .mockRejectedValueOnce(timeout)
      .mockRejectedValueOnce(busy)
      .mockResolvedValueOnce(saved('本场答案', 'reconfirm_required'))
    const readinessLoader = vi.fn<() => Promise<RegionReadiness>>()
      .mockResolvedValueOnce({ session_id: 7, scoring_configured: true, template_present: true, template_ready: true })
      .mockRejectedValue(timeout)
    const scan = await mountView({ saver: crossBankSaver, loader: partialSaveLoader, readinessLoader })
    scan.workspace.addEditorCommand(crossBankCommand)
    await settle()
    scan.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    expect(partialSaveLoader).toHaveBeenCalledExactlyOnceWith(7, undefined, operationId)
    expect(scan.host.textContent).toContain('题库判定资料已保存。本场评分依据待保存。')
    expect(crossBankSaver).toHaveBeenCalledOnce()
    scan.host.querySelector<HTMLButtonElement>('button[name="继续保存本场评分依据"]')!.click()
    await settle()
    expect(crossBankSaver.mock.calls[1]).toEqual(crossBankSaver.mock.calls[0])
    expect(scan.host.textContent).toContain('题库判定资料已保存。本场评分依据待保存。')
    expect(scan.host.textContent).toContain('请等任务结束后继续保存。')
    expect(scan.workspace.editorCommands).toEqual([crossBankCommand])
    const persisted = localStorage.getItem(CONFIG_WORKSPACE_STORAGE_KEY)!
    expect(JSON.parse(persisted)).toMatchObject({ sessionId: 7, pendingEvidenceOperationId: operationId })
    expect(persisted).not.toContain('题库判定点')
    expect(persisted).not.toContain('test-version')
    scan.unmount()

    const request = crossBankSaver.mock.calls[0]![1]
    const resumedLoader = vi.fn(async (_session: number, _signal?: AbortSignal, id?: string) => id
      ? { ...editor(), evidence_save: { ...bankOnly.evidence_save, request } } : editor())
    const resumed = await mountView({ saver: crossBankSaver, loader: resumedLoader, persistedWorkspace: persisted, readinessLoader })
    expect(resumedLoader).toHaveBeenCalledWith(7, undefined, operationId)
    expect(resumed.workspace.editorCommands).toEqual([crossBankCommand])
    expect(crossBankSaver).toHaveBeenCalledTimes(2)
    resumed.host.querySelector<HTMLButtonElement>('button[name="继续保存本场评分依据"]')!.click()
    await settle()
    expect(crossBankSaver).toHaveBeenCalledTimes(3)
    expect(crossBankSaver.mock.calls[2]).toEqual(crossBankSaver.mock.calls[0])
    expect(resumed.workspace.hasDirtyEditor).toBe(false)
    expect(JSON.parse(localStorage.getItem(CONFIG_WORKSPACE_STORAGE_KEY)!)).not.toHaveProperty('pendingEvidenceOperationId')
    expect(resumed.host.querySelector('.config-save-result')?.textContent).toContain('评分依据已保存。')
    expect(resumed.host.querySelector('.config-save-result')?.textContent).toContain('请重新确认题框')
    expect(resumed.host.querySelector('a[href$="/grading-run"]')).toBeNull()
    resumed.unmount()

    const missingLoad = vi.fn(async (_session: number, _signal?: AbortSignal, id?: string) => id
      ? { ...editor(), evidence_save: { bank_saved: false, config_saved: false } } : editor())
    const missingSaver = vi.fn(async () => saved())
    const missing = await mountView({ saver: missingSaver, loader: missingLoad, persistedWorkspace: persisted })
    expect(missing.host.querySelector('button[name="继续本次保存"]')).toBeNull()
    expect(missing.host.querySelector('button[name="继续保存本场评分依据"]')).toBeNull()
    missing.host.querySelector<HTMLButtonElement>('button[name="退出本次核对"]')!.click()
    await settle()
    expect(missingSaver).not.toHaveBeenCalled()
    expect(JSON.parse(localStorage.getItem(CONFIG_WORKSPACE_STORAGE_KEY)!)).not.toHaveProperty('pendingEvidenceOperationId')
    expect(missing.workspace.hasDirtyEditor).toBe(false)
    missing.unmount()
  })

  it('does not let an old save replace edits made after that request started', async () => {
    vi.useFakeTimers()
    try {
      const first = deferred<ConfigEditorSaveResponse>()
      const second = saved('旧答案')
      second.revision = 'c'.repeat(64)
      const automatic = vi.fn<(id:number, request:ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>>()
        .mockReturnValueOnce(first.promise).mockResolvedValueOnce(second)
      const active = await mountView({ saver: automatic })
      const field = active.host.querySelector<HTMLInputElement>('.rubric-unit-card__score')!
      const row_id = 'row-q12-p1-s1'
      active.host.querySelector<HTMLButtonElement>('.score-trigger')!.click()
      await nextTick()
      const note = active.host.querySelector<HTMLTextAreaElement>('.journal textarea')!
      note.value = '合并步骤并检查规则'
      note.dispatchEvent(new Event('input', {bubbles:true}))
      active.workspace.updateEditor({row_id, standard_answer:'留待确认'})
      field.focus()
      field.value = '97'
      field.dispatchEvent(new Event('input', { bubbles: true }))
      await vi.advanceTimersByTimeAsync(650)
      expect(automatic).toHaveBeenCalledExactlyOnceWith(7, {
        revision:'a'.repeat(64), edits:[{row_id,score:97}], commands:[],
      })
      expect(active.host.textContent).toContain('比 100 分少 3 分，可继续')
      expect(active.host.querySelector('.rubric-unit-card__score')).toBe(field)
      field.value = '100'
      field.dispatchEvent(new Event('input',{bubbles:true}))
      const earlier = saved('旧答案')
      earlier.rows[0]!.score = earlier.total_score = 97
      first.resolve(earlier)
      await vi.advanceTimersByTimeAsync(700)
      expect(automatic).toHaveBeenLastCalledWith(7, {
        revision:'b'.repeat(64), edits:[{row_id,score:100}], commands:[],
      })
      expect(automatic).toHaveBeenCalledTimes(2)
      expect(active.workspace.editorEdits).toEqual([{row_id,standard_answer:'留待确认'}])
      expect(active.workspace.effectiveTotalScore).toBe(100)
      expect(active.host.querySelector('.rubric-unit-card__score')).toBe(field)
      expect(active.host.textContent).not.toContain('比 100 分')
      expect(active.host.querySelector<HTMLTextAreaElement>('.journal textarea')!.value).toBe(note.value)
      active.workspace.updateEditor({row_id,score:96,suggested_score:true})
      await active.workspace.saveEditorChanges(automatic,vi.fn(),true)
      expect(automatic).toHaveBeenCalledTimes(2)
      active.workspace.updateEditor({row_id,score:99})
      expect(active.workspace.buildSaveRequest().edits).toEqual([{row_id,standard_answer:'留待确认',score:99}])
      active.unmount()
    } finally { vi.useRealTimers() }

    const pending = deferred<ConfigEditorSaveResponse>()
    const mounted = await mountView({ saver: vi.fn(() => pending.promise) })
    mounted.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: 'first draft', score: 101 })
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await nextTick()

    mounted.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: 'newer draft', score: 100 })
    const stale = saved('stale server answer')
    stale.rows[0]!.score = 101
    pending.resolve(stale)
    await settle()

    expect(mounted.workspace.hasDirtyEditor).toBe(true)
    expect(mounted.workspace.editorEdits).toEqual([
      { row_id: 'row-q12-p1-s1', standard_answer: 'newer draft', score: 100 },
    ])
    expect(mounted.workspace.editor?.rows[0]?.standard_answer).toBe('旧答案')
    expect(mounted.workspace.hasPendingSubmission).toBe(false)
    mounted.unmount()

    // 结构命令接管该题全部待保存行编辑；撤销命令后未保存状态按剩余编辑重算。
    const structureRow = (row_id: string, question_id: string, step_id: string, score: number) => ({
      row_id, question_id, part_id: 'P1', step_id, part_label: '第 1 问',
      question_type: 'proof', core_goal: `${question_id} ${step_id}`, score,
      standard_answer: '', accepted_answers: [], match_rule: '按要素',
      answer_only_max_score: null, require_final_answer: true, required_elements: [],
      deduction_rules: [], part_deduction_rules: [], final_answer_rule: '',
    })
    mounted.workspace.setEditor({
      session_id: 7, configured: true, revision: 'a'.repeat(64), total_score: 100,
      source: null, issues: [],
      rows: [structureRow('row-qa-s1', 'Q-A', 'S1', 4), structureRow('row-qa-s2', 'Q-A', 'S2', 6),
        structureRow('row-qb-s1', 'Q-B', 'S1', 10)],
    })
    const rows = mounted.workspace.effectiveEditorRows
    const target = targets(rows).get('row-qa-s1')!
    const note = { id:target.id, no:1, target, text:'与下一步合并，不改总分' }
    expect(prepare([note], new Set(['row-qa-s2'])).error).toBeTruthy()
    const packet = prepare([note], new Set()).packets[0]!
    expect(packet.request.row_ids).toEqual(['row-qa-s1','row-qa-s2'])
    const merge = resolveSuggestion(packet, {operation:'merge',patches:[{
      row_id:target.id,step_id:'S1',score:10,core_goal:'合并步骤',required_elements:['条件一','条件二'],
    }]}, new Map(rows.map(row=>[row.row_id,row])), new Set())
    const draft = buildDraft(rows,[merge])
    expect(draft.commands[0]?.parts[0]?.steps).toEqual([{step_id:'S1',score:10,core_goal:'合并步骤'}])
    expect(draft.edits).toEqual([{row_id:target.id,required_elements:['条件一','条件二']}])
    mounted.workspace.updateEditor({ row_id: 'row-qa-s1', score: 5 })
    mounted.workspace.updateEditor({ row_id: 'row-qa-s2', deduction_rules: ['不算步骤二'] })
    mounted.workspace.updateEditor({ row_id: 'row-qb-s1', score: 12 })
    mounted.workspace.updateEditor({ row_id: 'row-qa-s2', score: 8 })
    mounted.workspace.updateEditor({ row_id: 'row-qa-s2', score: 6 })
    expect(mounted.workspace.buildSaveRequest().edits).toEqual([
      { row_id: 'row-qa-s1', score: 5 },
      { row_id: 'row-qa-s2', deduction_rules: ['不算步骤二'] },
      { row_id: 'row-qb-s1', score: 12 },
    ])

    const commandA: ConfigEditorCommand = {
      kind: 'replace_question_structure', question_id: 'Q-A',
      parts: [{ part_id: 'P1', steps: [
        { step_id: 'S1', score: 10, core_goal: 'Q-A 合并步骤', source_step_ids: ['S1', 'S2'] },
      ] }],
    }
    mounted.workspace.addEditorCommand(commandA)

    const request = mounted.workspace.buildSaveRequest()
    expect(request.commands).toEqual([commandA])
    expect(request.edits).toEqual([{ row_id: 'row-qb-s1', score: 12 }])

    mounted.workspace.removeStructureCommand('Q-A')
    expect(mounted.workspace.editorCommands).toEqual([])
    expect(mounted.workspace.editorEdits).toEqual([{ row_id: 'row-qb-s1', score: 12 }])
    expect(mounted.workspace.hasDirtyEditor).toBe(true)

    mounted.workspace.addEditorCommand({
      kind: 'replace_question_structure', question_id: 'Q-B',
      parts: [{ part_id: 'P1', steps: [
        { step_id: 'S1', score: 10, core_goal: 'Q-B 步骤' },
      ] }],
    })
    expect(mounted.workspace.editorEdits).toEqual([])
    mounted.workspace.removeStructureCommand('Q-B')
    expect(mounted.workspace.editorCommands).toEqual([])
    expect(mounted.workspace.hasDirtyEditor).toBe(false)

    const job: JobResponse = {
      id: 1, job_type: 'config_generation', payload: { session_id: 7 },
      status: 'failed', progress: 1, stage: 'config_mapping', detail: '', error: null,
      cancel_requested: false, created_at: '', started_at: null, updated_at: '', finished_at: null,
      result: { outcome: 'complete', config_saved: true, mapping_status: 'reconfirm_required' },
    }
    const delayedReplacement = deferred<ConfigEditorResponse>()
    const editorLoader = vi.fn<() => Promise<ConfigEditorResponse>>()
      .mockResolvedValueOnce(editor('后台已保存的新答案', 'b'))
      .mockImplementationOnce(() => delayedReplacement.promise)
    const reopened = await mountView({ saver: vi.fn(async () => saved()), loader: editorLoader })
    reopened.unmount()
    reopened.jobs.track(job)
    reopened.workspace.attachJob(job.id, reopened.workspace.captureGenerationContext())
    const unmountReopened = reopened.mount()
    await settle()
    expect(editorLoader).toHaveBeenCalledExactlyOnceWith(7)
    expect(reopened.workspace.editor?.rows[0]?.standard_answer).toBe('后台已保存的新答案')
    unmountReopened()
    const unmountAgain = reopened.mount()
    await settle()
    expect(editorLoader).toHaveBeenCalledOnce()

    reopened.jobs.track({ ...job, id: 2 })
    reopened.workspace.attachJob(2, reopened.workspace.captureGenerationContext())
    await settle()
    reopened.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: '读取期间输入的草稿' })
    delayedReplacement.resolve(editor('迟到的读取结果', 'c'))
    await settle()
    expect(reopened.workspace.effectiveEditorRows[0]?.standard_answer).toBe('读取期间输入的草稿')
    expect(reopened.workspace.editor?.revision).toBe('b'.repeat(64))
    unmountAgain()

    const history = { ...job, status: 'succeeded', result: { ...job.result, outcome: 'stale' } } satisfies JobResponse
    const manualEditor = editor('后来手动保存的答案', 'd')
    const supersededRead = deferred<ConfigEditorResponse>()
    const staleLoader = vi.fn(() => supersededRead.promise)
    const manual = await mountView({ saver: vi.fn(async () => saved()), loader: staleLoader,
      initialEditor: manualEditor, readinessLoader: async () => ({
        session_id: 7, scoring_configured: true, template_present: true, template_ready: false,
      }) })
    manual.unmount()
    manual.jobs.track(history)
    manual.workspace.attachJob(job.id, manual.workspace.captureGenerationContext())
    const unmountManual = manual.mount()
    await settle()
    expect(staleLoader).not.toHaveBeenCalled()
    expect(manual.workspace.editor?.revision).toBe(manualEditor.revision)
    expect(manual.workspace.editor?.rows[0]?.standard_answer).toBe('后来手动保存的答案')
    expect(manual.host.querySelector('a[href$="/regions"]')?.textContent).toContain('继续标定')
    expect(manual.jobs.jobs[job.id]?.result.config_saved).toBe(true)
    expect(taskDetail(history)).toBe('本场评分依据已变化，原任务停止处理题框。')

    manual.jobs.track({ ...job, id: 2 })
    manual.workspace.attachJob(2, manual.workspace.captureGenerationContext())
    await settle()
    expect(staleLoader).toHaveBeenCalledExactlyOnceWith(7)
    manual.jobs.track({ ...history, id: 2 })
    supersededRead.resolve(editor('已经被替代的评分依据', 'b'))
    await settle()
    expect(manual.workspace.editor?.revision).toBe(manualEditor.revision)
    expect(manual.host.querySelector('a[href$="/regions"]')?.textContent).toContain('继续标定')
    unmountManual()
  })

})

beforeEach(() => {
  document.body.innerHTML = ''
  localStorage.clear()
  window.history.replaceState(null, '', '/sessions')
})
