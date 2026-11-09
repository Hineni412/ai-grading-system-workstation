import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type {
  ConfigEditorCommand,
  ConfigEditorResponse,
  ConfigEditorSaveRequest,
  ConfigEditorSaveResponse,
} from '../../../api/config-workspace'
import { ApiError } from '../../../api/errors'
import type { JobResponse } from '../../../api/jobs'
import { useConfigWorkspaceStore } from '../../../stores/config-workspace'
import { useSessionStore } from '../../../stores/session'
import SessionConfigView from '../../../views/SessionConfigView.vue'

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
  loader?: (sessionId: number) => Promise<ConfigEditorResponse>
  generator?: (sessionId: number, request: unknown) => Promise<JobResponse>
  initialEditor?: ConfigEditorResponse
  originalScores?: boolean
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
  workspace.setSource({ session_id: 7, source_id: 'e'.repeat(32), source_revision: 'f'.repeat(64),
    safe_filename: '数学卷.pdf', suffix: '.pdf', size_bytes: 12, sha256_prefix: 'c'.repeat(12),
    parse_state: 'ready', questions: [{ question_id: 'Q12', question_type: 'proof',
      question_preview: '证明题', answer_preview: '', answer_present: false, needs_review: false,
      local_answer_trusted: false, has_question_asset: false, has_answer_asset: false }] })
  workspace.setEditor(options.initialEditor ?? editor())
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(SessionConfigView, { editorSaver: options.saver, editorLoader: options.loader,
    generationSubmitter: options.generator })
  app.use(pinia)
  app.use(router)
  app.mount(host)
  await nextTick()
  return { host, workspace, unmount: () => app.unmount() }
}

describe('ConfigSaveResult', () => {

  it('keeps an answer typed during conflict reload before the field loses focus', async () => {
    const pending = deferred<ConfigEditorResponse>()
    const loader = vi.fn(() => pending.promise)
    const conflict = new ApiError({ kind: 'conflict', status: 409,
      code: 'config_revision_conflict', message: 'conflict', details: {}, requestId: 'safe', retryable: false })
    const saver = vi.fn(async () => { throw conflict })
    const mounted = await mountView({ saver, loader })
    mounted.workspace.updateEditor({ row_id: 'row-q12-p1-s1', score: 101 })
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()
    mounted.host.querySelector<HTMLButtonElement>('button[name="重新加载最新版本"]')!.click()
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="确认丢弃并重新加载"]')!.click()
    await settle()
    expect(loader).toHaveBeenCalledExactlyOnceWith(7)

    mounted.host.querySelector<HTMLButtonElement>('.rubric-unit-card__preview')!.click()
    await nextTick()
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
    const authoritative = { ...unknown, revision: 'b'.repeat(64), rows: unknown.rows.map(row => ({ ...row, standard_answer: '本地答案' })) }
    const loader = vi.fn(async () => authoritative)
    const mounted = await mountView({ saver: vi.fn(async () => { throw timeout }), loader,
      initialEditor: unknown, originalScores: true })
    mounted.host.querySelector<HTMLButtonElement>('.rubric-unit-card__preview')!.click()
    await nextTick()
    const answer = mounted.host.querySelector<HTMLTextAreaElement>('[aria-label="Q12 P1 S1 标准答案"]')!
    answer.value = '本地答案'
    answer.dispatchEvent(new Event('change', { bubbles: true }))
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await settle()

    expect(loader).toHaveBeenCalledExactlyOnceWith(7)
    expect(mounted.workspace.hasDirtyEditor).toBe(false)
    expect(mounted.workspace.saveStatus).toBe('success')
    expect(mounted.workspace.editor?.rows[0]?.score).toBeNull()
    expect(mounted.workspace.effectiveTotalScore).toBeNull()
    expect(mounted.host.textContent).toContain('总分待确定')
    expect(mounted.host.textContent).not.toContain('本次修改未保存')
  })

  it('does not let an old save replace edits made after that request started', async () => {
    const pending = deferred<ConfigEditorSaveResponse>()
    const mounted = await mountView({ saver: vi.fn(() => pending.promise) })
    mounted.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: 'first draft' })
    await nextTick()
    mounted.host.querySelector<HTMLButtonElement>('button[name="保存评分依据"]')!.click()
    await nextTick()

    mounted.workspace.updateEditor({ row_id: 'row-q12-p1-s1', standard_answer: 'newer draft' })
    pending.resolve(saved('stale server answer'))
    await settle()

    expect(mounted.workspace.hasDirtyEditor).toBe(true)
    expect(mounted.workspace.editorEdits).toEqual([
      { row_id: 'row-q12-p1-s1', standard_answer: 'newer draft' },
    ])
    expect(mounted.workspace.editor?.rows[0]?.standard_answer).toBe('旧答案')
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
    mounted.workspace.updateEditor({ row_id: 'row-qa-s1', score: 5 })
    mounted.workspace.updateEditor({ row_id: 'row-qa-s2', deduction_rules: ['不算步骤二'] })
    mounted.workspace.updateEditor({ row_id: 'row-qb-s1', score: 12 })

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
  })

})

beforeEach(() => {
  document.body.innerHTML = ''
  localStorage.clear()
  window.history.replaceState(null, '', '/sessions')
})
