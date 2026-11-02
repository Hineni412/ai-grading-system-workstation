import { afterEach, describe, expect, it, vi } from 'vitest';
import { createApp, nextTick, type App } from 'vue';
import { createPinia } from 'pinia';

import { ApiError } from '../api/errors';
import { questionBankApi } from '../api/question-bank';
import { classificationApi } from '../api/question-bank-classification'
import { questionBankCriteriaApi, type TrainingCriterionVersion, type TrainingCriterionWorkspace } from '../api/question-bank-criteria';
import TrainingCriterionReview from '../components/question-bank/TrainingCriterionReview.vue'
import QuestionBankTodo from '../components/question-bank/QuestionBankTodo.vue'
import ConfirmDialogHost from '../components/design-system/ConfirmDialogHost.vue'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useQuestionBankStore } from '../stores/question-bank'

const version: TrainingCriterionVersion = {
  version_id: 'a'.repeat(64),
  question_id: 17,
  version_number: 1,
  parent_version_id: null,
  source_content_hash: 'b'.repeat(64),
  schema_version: 'training-criteria-draft-v1',
  status: 'proposed',
  source_kind: 'backfill',
  source_reference: 'analysis:synthetic',
  criteria: {
    schema_version: 'training-criteria-draft-v1',
    question_id: 17,
    source_content_hash: 'b'.repeat(64),
    question_type: '计算题',
    points: [{
      point_id: 'p-process',
      target: '建立方程',
      observable_evidence: '列出正确等量关系',
      equivalent_rules: ['写出等价方程'],
      counterexamples: ['只有最终答案'],
    }],
    auxiliary_rules: ['书写清楚但不计入达成点数'],
    rationale: '依据标准答案拆分',
    confidence: 0.92,
    source_kind: 'combined_model',
  },
  criteria_hash: 'c'.repeat(64),
  quality_status: 'passed',
  quality_codes: [],
  created_by: 'criterion_backfill_job',
  decision_by: null,
  decision_note: null,
  decided_at: null,
  created_at: '2026-07-30 10:00:00',
  updated_at: '2026-07-30 10:00:00',
}

function workspace(
  current: TrainingCriterionVersion | null = version,
): TrainingCriterionWorkspace {
  const available = Boolean(
    current
    && current.quality_status === 'passed'
    && (current.status === 'proposed' || current.status === 'approved')
  )
  return {
    question_id: 17,
    state: available ? 'available' : (current?.status ?? 'missing'),
    available,
    revision: current ? 1 : 0,
    current_source_hash: 'b'.repeat(64),
    current_version: current,
    approved_version: null,
    versions: current ? [current] : [],
  }
}

const mounted: App[] = []

afterEach(() => {
  mounted.splice(0).forEach((app) => app.unmount())
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

function mountConfirmHost(): void {
  const el = document.createElement('div')
  document.body.append(el)
  const app = createApp(ConfirmDialogHost)
  app.mount(el)
  mounted.push(app)
}

function confirmDialog(): HTMLElement {
  const found = document.body.querySelector<HTMLElement>('[data-testid="app-confirm-dialog"]')
  if (!found) throw new Error('confirm dialog not open')
  return found
}

async function mountReview(): Promise<HTMLElement> {
  if (!vi.isMockFunction(questionBankApi.getSolutionEvidence)) {
    vi.spyOn(questionBankApi, 'getSolutionEvidence').mockResolvedValue({
      question_id: 17,
      available: false,
      evidence_version_id: null,
      status: null,
      evidence: null,
    })
  }
  const host = document.createElement('div')
  document.body.append(host)
  const app = createApp(TrainingCriterionReview, { questionId: 17 })
  app.mount(host)
  mounted.push(app)
  await vi.waitFor(() => {
    expect(host.textContent).not.toContain('正在读取判定点')
  })
  return host
}

describe('training criterion review', () => {

  it('saves edits and confirms them in one step', async () => {
    const blocked = {
      ...version,
      quality_status: 'failed' as const,
      quality_codes: [
        'calculation_process_missing',
        'unknown_dependency',
      ],
    }
    vi.spyOn(questionBankCriteriaApi, 'getWorkspace').mockResolvedValue(
      workspace(blocked),
    )
    const save = vi.spyOn(questionBankCriteriaApi, 'saveDraft').mockResolvedValue(
      workspace(version),
    )
    const confirm = vi.spyOn(questionBankCriteriaApi, 'review').mockResolvedValue(
      workspace({ ...version, status: 'approved' as const }),
    )
    const host = await mountReview()

    expect(host.querySelector('#criterion-review-title')?.textContent).toBe('判定点')
    expect(host.textContent).toContain('计算题不能只保留最终答案')
    expect(host.textContent).toContain('判定点之间的依赖关系不完整')
    expect(host.textContent).not.toContain('TRAINING EVIDENCE')
    expect(host.textContent).not.toContain('解题证据')
    expect(
      [...host.querySelectorAll('button')]
        .some((button) => button.textContent?.includes('批准')),
    ).toBe(false)

    const target = host.querySelector<HTMLInputElement>(
      'input[aria-label="第 1 个判定点目标"]',
    )
    expect(target).not.toBeNull()
    target!.value = '建立并求解方程'
    target!.dispatchEvent(new Event('input'))
    await nextTick()
    const saveButton = [...host.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '保存')
    saveButton?.click()

    await vi.waitFor(() => {
      expect(save).toHaveBeenCalledOnce()
      expect(confirm).toHaveBeenCalledOnce()
      expect(host.textContent).toContain('已保存并确认')
    })
    expect(save.mock.calls[0]?.[1]).toMatchObject({
      expected_revision: 1,
      parent_version_id: version.version_id,
      points: [{
        point_id: 'p-process',
        target: '建立并求解方程',
        observable_evidence: '列出正确等量关系',
      }],
    })
    expect(confirm.mock.calls[0]?.[1]).toMatchObject({
      version_id: version.version_id,
      action: 'approve',
    })
  })

  it('keeps the saved version visible when quality checks block confirmation', async () => {
    vi.spyOn(questionBankCriteriaApi, 'getWorkspace').mockResolvedValue(workspace())
    const stillBlocked = {
      ...version,
      quality_status: 'failed' as const,
      quality_codes: ['unknown_dependency'],
    }
    vi.spyOn(questionBankCriteriaApi, 'saveDraft').mockResolvedValue(
      workspace(stillBlocked),
    )
    vi.spyOn(questionBankCriteriaApi, 'review').mockRejectedValue(new ApiError({
      kind: 'validation',
      status: 422,
      code: 'criterion_quality_failed',
      message: 'criterion quality checks failed',
      details: {},
      requestId: 'req-quality-1',
      retryable: false,
    }))
    const host = await mountReview()

    const saveButton = [...host.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '保存')
    saveButton?.click()

    await vi.waitFor(() => {
      expect(host.textContent).toContain('已保存，但质量检查未通过')
    })
    expect(host.textContent).toContain('判定点之间的依赖关系不完整')
  })

  it('requires confirmation before regenerating only the selected question', async () => {
    vi.spyOn(questionBankCriteriaApi, 'getWorkspace').mockResolvedValue(
      workspace(null),
    )
    const start = vi.spyOn(
      questionBankCriteriaApi,
      'startBackfill',
    ).mockResolvedValue({
      run: {
        run_id: 'd'.repeat(64),
        mode: 'regenerate',
        status: 'pending',
        question_ids: [17],
        created_at: '2026-07-30 10:00:00',
        updated_at: '2026-07-30 10:00:00',
        finished_at: null,
        items: [{
          question_id: 17,
          status: 'pending',
          version_id: null,
          error_category: '',
          attempt_count: 0,
        }],
      },
      job: null,
    })
    const host = await mountReview()
    mountConfirmHost()
    const regenerate = [...host.querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.includes('重新生成'))
    regenerate?.click()

    await vi.waitFor(() => {
      const dialog = confirmDialog()
      expect(dialog.textContent).toContain('为这道题重新生成判定点？')
      expect(dialog.textContent).toContain('可能调用已配置的 AI 服务并产生费用')
    })
    ;[...confirmDialog().querySelectorAll<HTMLButtonElement>('button')]
      .find((button) => button.textContent?.trim() === '重新生成')!.click()

    await vi.waitFor(() => {
      expect(start).toHaveBeenCalledOnce()
      expect(host.textContent).toContain('完成后刷新这里')
    })
    expect(start.mock.calls[0]?.[0]).toEqual([17])
    expect(start.mock.calls[0]?.[2]).toBe('regenerate')
  })

  it('keeps the todo list rendered and reselects the next row after a criterion save', async () => {
    const repairItem = (id: number, questionNumber: string) => ({
      id,
      question_number: questionNumber,
      paper_title: `TEST-试卷${id}`,
      missing: ['knowledge_points'],
      blocked_reason: '题目内容或图片无法读取，请先检查原题',
      blocked_kind: 'source',
      type_pending_reason: '',
      no_match: {},
      type_scope: 'volume',
      legacy_unclassified: false,
      stem_preview: '',
      revision: `rev${id}`,
    })
    const previewPayload = (items: unknown[]) => ({
      kind: 'all',
      fingerprint: 'f'.repeat(64),
      key_step_volume_ids: [],
      criteria_review: [],
      pool_review_job_id: null,
      model_calls: 0,
      scanned_count: 2,
      question_count: 2,
      repairable_count: 0,
      counts: { tags: 0, evidence: 0, criteria: 0, skills: 0, types: 0, knowledge_points: 0 },
      todo_counts: { criteria: 0, source: items.length, no_link: 0, pool: 0, ai: 0 },
      repair_step_counts: { analysis: 0, types: 0, types_junior: 0, knowledge_points: 0, skills: 0 },
      completion_summary: { question_count: 2, complete_count: 2 - items.length,
        awaiting_classification_count: 0, needs_attention_count: items.length,
        basic_complete_count: 2 - items.length, training_ready_count: 2 - items.length,
        diagnostics_pending_count: 0, diagnostics_unmatched_count: 0,
        classification_matched_count: 2 - items.length, classification_unmatched_count: 0,
        classification_pending_count: items.length },
      items,
    })
    vi.spyOn(classificationApi, 'overview').mockResolvedValue({ fields: [], question_count: 0,
      question_meta: {}, notices: [], review_jobs: [], type_review_jobs: [], legacy_skill_reviews: [] })
    const item1 = repairItem(1, '1')
    const item2 = repairItem(2, '2')
    let saved = false
    vi.spyOn(questionBankApi, 'repairSummary').mockImplementation(() => Promise.resolve({
      ...previewPayload(saved ? [item2] : [item1, item2]), items: [],
    } as never))
    vi.spyOn(questionBankApi, 'repairPage').mockImplementation((_lane, page) => {
      const items = saved ? [item2] : [item1, item2]
      return Promise.resolve({ ...previewPayload(items), items: items.slice((page - 1) * 20, page * 20),
        page, page_size: 20, page_total: items.length } as never)
    })
    vi.spyOn(questionBankApi, 'listQuestions').mockResolvedValue({ items: [], total: 0 } as never)
    vi.spyOn(questionBankApi, 'getQuestion').mockImplementation((id) => Promise.resolve({
      id,
      revision: `rev${id}`,
      question_text: `TEST-题干${id}`,
      rich_content: { question_blocks: [], answer_blocks: [] },
      previews: [],
      tags: [],
      criteria_needs_review: false,
      labels: { knowledge_points: [], skills: [] },
    } as never))
    vi.spyOn(questionBankApi, 'getCurriculum').mockResolvedValue({ volumes: [] } as never)
    vi.spyOn(questionBankApi, 'getSolutionEvidence').mockResolvedValue({
      question_id: 1,
      available: false,
      evidence_version_id: null,
      status: null,
      evidence: null,
    })
    vi.spyOn(questionBankApi, 'standardSummary').mockResolvedValue({
      counts: { ready: 0 }, pending_suggestion_count: 0,
      approved_unpublished_skill_count: 0, active_run: null,
    } as never)
    vi.spyOn(questionBankApi, 'skillCandidateSummary').mockResolvedValue({
      counts: { ready: 0 }, pending_suggestion_count: 0,
      approved_unpublished_skill_count: 0, active_run: null,
    } as never)
    vi.spyOn(questionBankCriteriaApi, 'getWorkspace').mockResolvedValue(workspace())
    vi.spyOn(questionBankCriteriaApi, 'saveDraft').mockImplementation(async () => {
      saved = true
      window.dispatchEvent(new CustomEvent('api-data-written', {
        detail: '/api/question-bank/criteria/questions/1/drafts',
      }))
      return workspace(version)
    })
    vi.spyOn(questionBankCriteriaApi, 'review').mockImplementation(async () => {
      window.dispatchEvent(new CustomEvent('api-data-written', {
        detail: '/api/question-bank/criteria/questions/1/review',
      }))
      return workspace({ ...version, status: 'approved' as const })
    })

    const pinia = createPinia()
    const scope = useCurriculumScopeStore(pinia)
    scope.selectedVolumeId = 'vol-1'
    const bank = useQuestionBankStore(pinia)
    const host = document.createElement('div')
    document.body.append(host)
    const app = createApp(QuestionBankTodo, { index: null, pendingCount: 0 })
    app.use(pinia)
    app.mount(host)
    mounted.push(app)

    await vi.waitFor(() => {
      expect(host.querySelectorAll('.qb-todo-row')).toHaveLength(2)
    })
    const todoRows = () => [...host.querySelectorAll<HTMLElement>('.qb-todo-row')]
    todoRows()[0]!.click()
    await vi.waitFor(() => {
      expect([...host.querySelectorAll<HTMLButtonElement>('.qb-task-bar button')]
        .some(button => button.textContent?.includes('修改判定点'))).toBe(true)
    })
    ;[...host.querySelectorAll<HTMLButtonElement>('.qb-task-bar button')]
      .find((button) => button.textContent?.includes('修改判定点'))!.click()
    await vi.waitFor(() => {
      expect(
        [...host.querySelectorAll<HTMLButtonElement>('section.qb-evidence-summary header button')]
          .some((button) => button.textContent?.trim() === '保存'),
      ).toBe(true)
    })
    ;[...host.querySelectorAll<HTMLButtonElement>('section.qb-evidence-summary header button')]
      .find((button) => button.textContent?.trim() === '保存')!.click()

    await vi.waitFor(() => {
      expect(bank.selectedQuestionId).toBe(2)
    })
    expect(host.querySelector('.qb-todo-row.is-selected')?.textContent).toContain('TEST-试卷2')
  })
})
