import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { assemblyApi, decodeAssemblyDraft, defaultPaperRules, type AssemblyDraft } from '../api/assembly';
import { ApiError } from '../api/errors';
import type { JobResponse } from '../api/jobs';

beforeEach(() => setActivePinia(createPinia()))
afterEach(() => vi.restoreAllMocks())

describe('assembly draft save queue', () => {

  function serverDraft(revision: string, order: number[]): AssemblyDraft {
    return {
      basket_ids: [...order],
      order_ids: [...order],
      sections: [],
      title: '',
      header_text: '',
      include_answer: true,
      layout_mode: 'sequential',
      preview_mode: 'teacher',
      revision,
    }
  }

  async function flush(): Promise<void> {
    for (let i = 0; i < 10; i += 1) await Promise.resolve()
  }

  it('keeps the draft in sync through queued edits, export, record restore, and save conflict', async () => {
    const { useAssemblyStore } = await import('../stores/assembly')
    const { JOB_STORAGE_KEY, useJobStore } = await import('../stores/jobs')
    const pending: Array<{
      call: { revision: string; order: number[] }
      resolve: (draft: AssemblyDraft) => void
      reject: (error: unknown) => void
    }> = []
    const getDraft = vi.fn(async () => serverDraft('rev-a', [1, 2, 3]))
    const api = {
      ...assemblyApi,
      getDraft,
      saveDraft: vi.fn((revision: string, draft: AssemblyDraft) =>
        new Promise<AssemblyDraft>((resolve, reject) => {
          pending.push({ call: { revision, order: [...draft.order_ids] }, resolve, reject })
        })),
      resolveQuestions: vi.fn(async () => ({ items: [], missing_question_ids: [] })),
      listRecords: vi.fn(async () => ({ items: [], total: 0 })),
      restoreRecord: vi.fn(assemblyApi.restoreRecord),
    }
    const store = useAssemblyStore()
    await store.load({ api })

    // Three rapid moves apply to the local draft before any PUT resolves.
    const saves = [
      store.moveQuestion(1, 1),
      store.moveQuestion(3, -1),
      store.moveQuestion(2, 1),
    ]
    expect(store.draft.order_ids).toEqual([3, 2, 1])
    expect(pending).toHaveLength(1)
    expect(pending[0]!.call).toEqual({ revision: 'rev-a', order: [2, 1, 3] })

    let queueSettled = false
    const settled = store.whenSaved().then(() => { queueSettled = true })
    pending[0]!.resolve(serverDraft('rev-b', [2, 1, 3]))
    await flush()

    // The queued edits coalesce into one follow-up PUT that chains the
    // returned revision and carries the latest local order.
    expect(pending).toHaveLength(2)
    expect(pending[1]!.call).toEqual({ revision: 'rev-b', order: [3, 2, 1] })
    expect(queueSettled).toBe(false)

    pending[1]!.resolve(serverDraft('rev-c', [3, 2, 1]))
    await settled
    expect(await Promise.all(saves)).toEqual([true, true, true])
    expect(store.draft.revision).toBe('rev-c')
    expect(store.draft.order_ids).toEqual([3, 2, 1])
    expect(store.saveState).toBe('idle')
    expect(await store.whenSaved()).toBe(true)

    const queuedExport: JobResponse = {
      id: 71, job_type: 'assembly_export', payload: { draft_revision: 'rev-c' }, result: {},
      status: 'queued', progress: 0, stage: '', detail: '', error: null, cancel_requested: false,
      created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
      started_at: null, finished_at: null,
    }
    expect(store.canExport).toBe(true)

    // 收起暂停提醒只能改变本机索引。导出回执仍需更新原草稿，且索引不保存资料。
    const jobs = useJobStore()
    jobs.track(queuedExport)
    jobs.track({ ...queuedExport, status: 'paused' })
    jobs.setMuted([queuedExport.id], true)
    const refs = JSON.parse(localStorage.getItem(JOB_STORAGE_KEY) ?? '[]')
    expect(refs).toContainEqual({
      id: 71, jobType: 'assembly_export', trackedAt: expect.any(String), mutedStatus: 'paused',
    })
    expect(jobs.jobs[71]?.status).toBe('paused')
    expect(store.draft.order_ids).toEqual([3, 2, 1])

    getDraft.mockResolvedValueOnce(serverDraft('rev-cleared', []))
    jobs.track({ ...queuedExport, status: 'succeeded', progress: 1, result: { draft_cleared: true } })
    expect(jobs.references.get(71)?.mutedStatus).toBeUndefined()
    await flush()
    expect(store.draft).toEqual(serverDraft('rev-cleared', []))
    expect(store.canExport).toBe(false)

    api.restoreRecord.mockResolvedValueOnce(serverDraft('rev-restored', [3, 2, 1]))
    expect(await store.restoreRecord('record-1')).toBe(true)
    expect(api.restoreRecord).toHaveBeenCalledWith('record-1', 'rev-cleared')

    // A rejected PUT reloads the authoritative draft and reports the conflict.
    getDraft.mockResolvedValueOnce(serverDraft('rev-server', [7, 8]))
    const failed = store.moveQuestion(3, 1)
    expect(store.draft.order_ids).toEqual([2, 3, 1])
    await flush()
    expect(pending).toHaveLength(3)
    pending[2]!.reject(new ApiError({
      kind: 'conflict',
      status: 409,
      code: 'assembly_draft_conflict',
      message: 'conflict',
      details: {},
      requestId: 'req-conflict',
      retryable: false,
    }))
    expect(await failed).toBe(false)
    expect(getDraft).toHaveBeenCalledTimes(3)
    expect(store.draft.revision).toBe('rev-server')
    expect(store.draft.order_ids).toEqual([7, 8])
    expect(store.saveState).toBe('conflict')
    expect(store.message).toBe('组卷草稿已经被另一个窗口更新，请重新加载后再保存。')
    expect(await store.whenSaved()).toBe(false)
    expect(store.canExport).toBe(false)

    // 首次加入班级候选题时复用已加载的题面，慢保存期间仍能打开组卷篮。
    getDraft.mockResolvedValueOnce(serverDraft('rev-empty', []))
    await store.load({ api })
    expect(store.draft.revision).toBe('rev-empty')
    api.resolveQuestions.mockClear()
    const preview = {
      id: 9, revision: 'q9', question_number: '9', question_type: '选择题',
      question_text: '测试题面', answer_text: null, difficulty: '3', paper_title: null,
      tags: [], asset_urls: [], score_value: 3,
    }
    const firstAdd = store.saveClassDraft({ ...serverDraft('rev-empty', [9]), practice_rules: defaultPaperRules() }, preview)
    expect(api.saveDraft).toHaveBeenLastCalledWith('rev-empty', expect.anything(), undefined, true)
    expect(store.draft.practice_rules).toMatchObject({ purpose: 'handout', question_count: 20 })
    expect(store.selectedQuestionCount).toBe(1)
    expect(store.orderedQuestions).toEqual([preview])
    expect(store.saveState).toBe('saving')
    expect(api.resolveQuestions).not.toHaveBeenCalled()
    expect(pending[3]!.call).toEqual({ revision: 'rev-empty', order: [9] })
    const previous = serverDraft('a'.repeat(64), [])
    getDraft.mockResolvedValueOnce(decodeAssemblyDraft({ ...previous, practice_rules: true }))
    pending[3]!.reject(new Error('save failed'))
    expect(await firstAdd).toBe(false)
    expect(store.selectedQuestionCount).toBe(0)
    expect(store.orderedQuestions).toEqual([])
    expect(store.draft.practice_rules).toMatchObject({ purpose: 'handout', question_count: 10 })
    expect(store.saveState).toBe('error')

    // 班级组卷拒绝近期原题后，老师仍可从其他入口手动选入同一道题。
    const empty = { ...serverDraft('rev-lesson', []), practice_rules: defaultPaperRules() }
    getDraft.mockResolvedValue(empty)
    await store.load({ api })
    const reason = '这道题属于所选班级近期已做原题，请调整选题或近期排除次数。'
    const rejected = new ApiError({
      kind: 'validation', status: 422, code: 'assembly_practice_rule', message: reason,
      details: {}, requestId: 'req-rule', retryable: false,
    })
    api.saveDraft.mockRejectedValueOnce(rejected)
    expect(await store.saveClassDraft({ ...empty, basket_ids: [10], order_ids: [10] })).toBe(false)
    expect(api.saveDraft).toHaveBeenLastCalledWith('rev-lesson', expect.anything(), undefined, true)
    expect(store.message).toContain(reason)
    expect(store.selectedQuestionCount).toBe(0)
    expect(store.orderedQuestions).toEqual([])
    expect(store.saveState).toBe('idle')
    expect(await store.whenSaved()).toBe(true)
    api.saveDraft.mockResolvedValueOnce(serverDraft('rev-next', [10]))
    expect(await store.addQuestions([10])).toBe(true)
    expect(api.saveDraft).toHaveBeenLastCalledWith('rev-lesson', expect.anything(), undefined, false)
    expect(store.draft.order_ids).toEqual([10])
    expect(store.message).toBe('')

    getDraft.mockResolvedValue(serverDraft('rev-next', [10]))
    api.saveDraft.mockRejectedValueOnce(rejected)
    expect(await store.addQuestions([9])).toBe(false)
    expect(store.draft.order_ids).toEqual([10])
    expect(store.canExport).toBe(true)
    getDraft.mockRejectedValueOnce(new Error('offline'))
    api.saveDraft.mockRejectedValueOnce(rejected)
    expect(await store.addQuestions([9])).toBe(false)
    expect(store.saveState).toBe('error')
    expect(store.canExport).toBe(false)
    await store.load({ api })
    expect(store.draft.order_ids).toEqual([10])
    expect(store.canExport).toBe(true)
  })

})
