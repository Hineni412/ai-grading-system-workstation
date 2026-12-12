import { createPinia } from 'pinia'
import { createApp, h, nextTick, ref, type App, type VNode } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { trainingApi, type PersonalizedRecommendationDraft as Draft, type PersonalizedRecommendationItem,
  type TrainingPaperDetail as PaperDetail, type TrainingPaperSummary } from '../../../api/training'
import { questionBankApi } from '../../../api/question-bank'
import PersonalizedRecommendationDraft from '../../../components/training/PersonalizedRecommendationDraft.vue'
import PaperSettingsPanel from '../../../components/knowledge-training/PaperSettingsPanel.vue'
import TrainingPaperDetail from '../../../components/training/TrainingPaperDetail.vue'
import TrainingPaperList from '../../../components/training/TrainingPaperList.vue'
import { EMPTY_SOURCE_FILTERS, validPaperQuestionCount } from '../paper-selection-session'

let app: App | undefined
let root: HTMLDivElement | undefined

afterEach(() => {
  app?.unmount()
  root?.remove()
  vi.restoreAllMocks()
})

function mount(render: () => VNode) {
  const container = document.createElement('div')
  document.body.append(container)
  root = container
  const component = { render: () => null }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component }, { path: '/question-assembly', component }, { path: '/question-bank', component }],
  })
  app = createApp({ render }).use(createPinia()).use(router)
  app.mount(container)
  return container
}

function draft(id: string, time: string): TrainingPaperSummary {
  return {
    draft_id: id, kind: 'training', title: '合成训练卷', class_label: '合成班',
    student_count: 2, question_count: 10, paper_mode: 'individual',
    created_at: `2026-07-30 ${time}`, printed_at: null, last_activity_at: '2026-07-30 14:00:00',
    stage: 'draft', group: 'needs_you', missing_student_names: [],
    counts: { printed: 0, returned: 0, missing: 0, scan_issue_pages: 0, to_judge: 0,
      to_review: 0, review_points: 0, to_publish: 0, published: 0, failed_print: 0 },
  }
}

it('distinguishes same-day drafts and shows their review stage and actual question range', async () => {
  const first = draft('synthetic-a', '09:15:10')
  const sameMinute = draft('synthetic-b', '09:15:12')
  const later = draft('synthetic-c', '11:30:00')
  const detail = ref<PaperDetail>({
    summary: first, handout: null,
    students: [2, 7].map(count => ({
      student_id: `SYN-${count}`, student_name: `合成学生${count}`, class_label: '合成班', item_count: count,
      estimated_minutes: count === 2 ? 9 : undefined,
      paper_instance_id: null, submission_id: null, print: null, returned: null, judged: null,
      met_count: null, total_count: null, review_points: null, mastery: null,
    })),
  })
  const container = mount(() => h('div', [
    h(TrainingPaperList, { items: [first, sameMinute, later], selectedId: first.draft_id }),
    h(TrainingPaperDetail, { detail: detail.value }),
  ]))

  const dates = [...container.querySelectorAll('.tpl__date')].map(el => el.textContent)
  expect(dates).toEqual(['07月30日 09:15 · etic-a', '07月30日 09:15 · etic-b', '07月30日 11:30'])
  expect(container.querySelector('.tpd__meta')?.textContent).toContain('实配 2–7 题 / 目标 10 题')
  expect(container.querySelector('.tpd__stats')?.textContent).toContain('等待审核')
  expect([...container.querySelectorAll('.tpd__minutes')].map(el => el.textContent)).toEqual(['预计约 9 分钟'])
  expect(container.querySelector('.tpd__stats')?.textContent).not.toContain('等待打印')

  detail.value = { ...detail.value, summary: { ...first, stage: 'to_print' } }
  await nextTick()
  expect(container.querySelector('.tpd__stats')?.textContent).toContain('等待打印')
})

it('applies each teaching preset and keeps the individual controls editable', async () => {
  const mode = ref<'individual' | 'shared'>('individual')
  const count = ref(10)
  const cap = ref(8)
  const written = ref(2)
  const unmeasured = ref(0)
  const quota = ref(0)
  const recentHandoutDays = ref<number>()
  const container = mount(() => h(PaperSettingsPanel, {
    studentIds: [], selectedStudents: [], summary: '', volumeId: '', scopeKeys: [], valid: true,
    questionCount: count.value, difficultyMax: cap.value, lossStepMatching: 'preferred', sourceFilters: EMPTY_SOURCE_FILTERS,
    paperMode: mode.value, maxConsolidationQuestions: quota.value, maxUnmeasuredQuestions: unmeasured.value,
    maxWrittenQuestions: written.value, recentHandoutDays: recentHandoutDays.value,
    'onUpdate:recentHandoutDays': (value: number) => { recentHandoutDays.value = value },
    'onUpdate:questionCount': (value: number) => { count.value = value },
    'onUpdate:difficultyMax': (value: number) => { cap.value = value },
    'onUpdate:maxWrittenQuestions': (value: number) => { written.value = value },
    'onUpdate:maxUnmeasuredQuestions': (value: number | null) => { unmeasured.value = value ?? 0 },
    'onUpdate:maxConsolidationQuestions': (value: number | null) => { quota.value = value ?? 0 },
  }))
  const input = container.querySelector<HTMLInputElement>('input[aria-label="巩固题最多"]')!
  expect(input.value).toBe('0')
  expect(input.max).toBe('10')
  const handoutDays = container.querySelector<HTMLInputElement>('input[aria-label="近期已导出讲义排除天数"]')!
  expect([handoutDays.value, handoutDays.min, handoutDays.step]).toEqual(['30', '0', '1'])
  handoutDays.value = '0'
  handoutDays.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  expect(recentHandoutDays.value).toBe(0)
  expect(container.querySelector<HTMLInputElement>('input[aria-label="近期原题排除次数"]')?.value).toBe('3')
  const number = container.querySelector<HTMLInputElement>('input[aria-label="每卷题数"]')!
  expect([number.min, number.max]).toEqual(['4', '12'])
  expect([3, 4, 12, 13].map(value => validPaperQuestionCount('training', value))).toEqual([false, true, true, false])
  const presets = [...container.querySelectorAll<HTMLButtonElement>('[aria-label="教学预设"] button')]
  expect(presets.map(button => button.textContent)).toEqual(['精准补弱', '综合摸底', '优生拔高'])
  const settings = [[6, 8, 2, 0, 0], [10, 8, 3, 5, 0], [6, 10, 4, 3, 3]]
  for (const [index, preset] of presets.entries()) {
    preset.click()
    await nextTick()
    expect([count.value, cap.value, written.value, unmeasured.value, quota.value]).toEqual(settings[index])
    expect(preset.getAttribute('aria-pressed')).toBe('true')
  }
  input.value = '2'
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  expect(quota.value).toBe(2)

  mode.value = 'shared'
  await nextTick()
  expect(container.querySelector('input[aria-label="巩固题最多"]')).toBeNull()
  expect(container.querySelector('[aria-label="教学预设"]')).toBeNull()
})

it('shows time, difficulty water level, interview warning and actionable gaps in draft review', async () => {
  const item: PersonalizedRecommendationItem = {
    item_id: 'synthetic-item', item_order: 1, slot: 1, question_id: 10, question_number: '10',
    stage: 'direct', target: { stable_key: 'synthetic-type', repeated_stall: true }, matched_key: 'synthetic-type',
    matched_name: '合成题型', criterion_version_id: 'synthetic', criterion_point_count: 2, difficulty: 7.4,
    estimated_minutes: 6, mastery_level_label: '基础稳 · 压轴未过', repeated_stall: true,
    step_match_names: ['找等量关系'], source_paper: '合成卷', reason: '合成配题说明', locked: false,
    replacement_history: [],
  }
  const result: Draft = {
    draft_id: 'a'.repeat(64), status: 'draft', revision: 1, config: { question_count: 4 }, warnings: [], history: [],
    students: [{
      student_id: 'SYN-1', student_code: 'SYN-1', student_name: '合成学生一', class_id: '合成班',
      selection_mode: 'mastery_targeted', targets: [{ ...item.target, display_name: '合成题型' }], items: [item],
      estimated_minutes: 6, shortages: [{ stage: 'direct', missing_count: 3 }], warnings: [],
      gap_breakdown: { missing_criteria: 2, beyond_progress: 1, difficulty: 3, recent: 4, recent_handout: 7, quota: 5 },
    }, {
      student_id: 'SYN-2', student_code: 'SYN-2', student_name: '旧草稿样本', class_id: '合成班',
      selection_mode: 'mastery_targeted', targets: [], warnings: [], shortages: [],
      items: [{ ...item, estimated_minutes: undefined, mastery_level_label: undefined, repeated_stall: undefined }],
    }],
  }
  vi.spyOn(trainingApi, 'getPersonalizedDraft').mockResolvedValue(result)
  vi.spyOn(trainingApi, 'listPaperInstances').mockResolvedValue([])
  vi.spyOn(trainingApi, 'listPaperBatches').mockResolvedValue([])
  vi.spyOn(trainingApi, 'getPersonalizedDraftKeyStepMatches').mockResolvedValue({ students: {} })
  vi.spyOn(questionBankApi, 'listQuestions').mockResolvedValue({ items: [], page: 1, page_size: 1, total: 0, total_pages: 0 })
  const container = mount(() => h(PersonalizedRecommendationDraft, {
    initialDraftId: result.draft_id, purpose: 'training', diagnosis: null, scope: { mode: 'all', student_ids: [] },
    examScope: { mode: 'current', session_ids: [] }, questionCount: 4, excludeCurrentExamOriginals: true,
  }))
  await vi.waitFor(() => {
    expect(container.querySelector('.review-summary')?.textContent).toContain('预计约 6 分钟')
    const card = container.querySelector('[data-review-item="synthetic-item"]')
    expect(card?.textContent).toContain('预计约 6 分钟')
    expect(card?.textContent).toContain('基础稳 · 压轴未过')
    expect(card?.textContent).toContain('反复卡点 · 建议面批')
    expect(card?.textContent).toContain('找等量关系')
    expect(container.querySelector('.review-stalled-targets')?.textContent).toContain('合成题型')
    const gaps = container.querySelector('[aria-label="配题缺口原因"]')
    for (const text of ['缺训练判定点 2 题', '含未教内容 1 题', '超出难度范围 3 题', '近期做过原题 4 题', '近期已导出讲义排除 7 道', '受解答题或同型上限限制 5 题'])
      expect(gaps?.textContent).toContain(text)
    expect(gaps?.querySelector('a')?.getAttribute('href')).toBe('/question-bank?tab=todo')
  })
  const reviewBody = container.querySelector<HTMLElement>('.review-reader__body')!
  reviewBody.scrollTo = vi.fn()
  container.querySelectorAll<HTMLButtonElement>('.personalized-student-list button')[1]?.click()
  await nextTick()
  expect(container.textContent).toContain('旧草稿样本')
  expect(container.textContent).not.toContain('预计约')
  expect(container.querySelector('[aria-label="配题缺口原因"]')).toBeNull()
})
