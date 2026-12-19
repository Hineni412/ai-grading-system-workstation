import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createApp, nextTick } from 'vue';

import type { ConfigEditorEdit, ConfigEditorRow } from '../api/config-workspace'
import RubricEditorTable from '../components/config/RubricEditorTable.vue'
import type { ResultsCenterItem, ResultsCenterResponse, ResultsCenterStudent } from '../api/results-center';
import type { ReviewConfirmResponse, ReviewItem, ReviewRubricSection } from '../api/review';
import { confirmReviewItem, fetchCropLayout, fetchReviewItems, fetchReviewRubric } from '../api/review';
import { fetchRegionWorkspace, type RegionWorkspace } from '../api/template-regions';
import { clearReviewRubrics } from '../components/review/review-rubric-cache';
import ReviewScoringInspector from '../components/review/ReviewScoringInspector.vue'
import StudentPaperPanel from '../components/results-center/StudentPaperPanel.vue'
import { resetRegionWorkspaceCache } from '../components/results-center/student-paper';
import { useReviewDraftStore } from '../stores/review-drafts';
import { useReviewQueueStore } from '../stores/review-queue';

async function checkResultsGuidance() {
  const { combinedGroupMembers, groupScoreOf, groupStructureFor } = await import('../components/results-center/results-overview')
  const { resolvedItemRate } = await import('../components/results-center/matrix-inspection')
  const combined = { ...panelItem, question_id: '合计', combined_group: true, combined_group_members: ['Q1', 'Q2'] }
  const withGroup = { ...panelStudent, items: [combined] }
  const split = { ...panelStudent, student_id: 4, items: ['Q1', 'Q2', 'Q3'].map(question_id => (
    { ...panelItem, question_id, score_awarded: 3, max_score: 3 }
  )) }
  // Q3 只在有小问分的学生中出现，也不属于合并组。
  const members = combinedGroupMembers([combined, ...split.items], [withGroup, split]).get('合计')!
  expect([...members]).toEqual(['Q1', 'Q2'])
  expect(groupScoreOf({ ...split, items: split.items.slice(0, 1) }, '合计', members)).toBeNull()
  expect(groupStructureFor([withGroup, split], '合计', members)).toEqual({ full: 1, partial: 1, zero: 0, resolved: 2 })
  expect(resolvedItemRate(panelItem)).toBe(.5)
  expect(resolvedItemRate({ ...panelItem, score_status: 'failed' })).toBeNull()
  const { causeLocation, sharesClass } = await import('../components/results-center/results-navigation')
  const { guideFor, suggestedQuestions } = await import('../components/results-center/results-guide')
  const { currentFindings } = await import('../components/results-center/finding-groups')
  const api = await import('../api/overview-findings')
  const { default: Guide } = await import('../components/results-center/OverviewFindings.vue')
  expect(causeLocation({ theme: '机制甲' })).toEqual({ causeView: 'mechanisms', mechanism: '机制甲' })
  expect(causeLocation({ theme: '计算与化简|符号与变向失误' })).toEqual({ causeView: 'mechanisms', mechanism: '符号与变向失误' })
  expect(causeLocation({ causeView: 'steps', step: 'step-x', mechanism: '旧值' })).toEqual({ causeView: 'steps', step: 'step-x' })
  expect(causeLocation({ causeView: 'steps', focus: 'step-x' })).toEqual({ causeView: 'steps', step: 'step-x' })
  expect(causeLocation({ causeView: 'mechanisms', focus: '符号与变向失误' }))
    .toEqual({ causeView: 'mechanisms', mechanism: '符号与变向失误' })
  const { readable, compare, casesOf } = await import('../components/results-center/cause-workspace')
  expect(readable('part-2-step-1 · sk_bnu24_math_g7_upper_5_2_202 · 移项未变号')).toBe('移项未变号')
  const { includeCause } = await import('../components/results-center/cause-lesson')
  const context = { session: 5, className: '模拟班', limit: 1, axis: 'skill' as const, key: 'step-x', revision: 'v1' }
  const attempt = { exam: 5, q: 'Q1', state: 'independent', step: 'a', origins: [], points: [], kind: '符号与变向失误' } as unknown as Parameters<typeof includeCause>[2]
  const hit = { ...attempt, uid: 1, skill: 'target', cause_key: 'move', case_id: 'same', repeated: true }
  const past = { ...hit, exam: 3, skill: 'other', pattern: '移项未变号' }
  expect(compare([hit, { ...past, exam: 4, cause_key: 'expand' }, past], 1, 5, true)).toEqual([hit, past])
  const different = { ...past, kind: '公式/运算法则错用' }
  expect(compare([hit, { ...past, exam: 4, cause_key: 'expand' }, different], 1, 5, true)).toEqual([hit, different])
  const confirmed = { ...past, kind: '', action_confirmed: true }
  const goalOnly = { ...past, exam: 4, kind: '', action_confirmed: false }
  expect(compare([hit, goalOnly, confirmed], 1, 5, true)).toEqual([hit, confirmed])
  expect(compare([hit, goalOnly], 1, 5, true)).toEqual([hit])
  expect(casesOf([hit, { ...hit, q: 'Q2', pattern: '移项未变号' }])).toHaveLength(1)
  const planItem = { teaching: { included: false, sampleIds: [], plugins: { paper: false } }, parts: { p: false }, samples: { wrong: [] }, added: [], text: '教师补充' }
  const draft = { session_id: 5, class_name: '模拟班', revision: 6, plan: { cards: {
    c: { arranged: false, tier: '不讲', items: { Q1: planItem } },
  } } }
  const item = { id: 'Q1', parts: [{ key: 'p', steps: [{ id: 'a' }] }],
    studio: { samples: [{ id: '9:8' }] }, lesson_samples: { wrong: [{ key: '9:8' }] }, crop_pool: [{ key: '9:8' }] }
  const state = { draft, deck: { cards: { c: { id: 'c', items: [item] } } } } as unknown as Parameters<typeof includeCause>[0]
  const result = includeCause(state, context, attempt, '9:8')
  expect(result.plan.cards.c).toMatchObject({ arranged: true, tier: '精讲', items: {
    Q1: { text: '教师补充', parts: { p: true }, samples: { wrong: ['9:8'] },
      teaching: { included: true, sampleIds: ['9:8'], plugins: { paper: true } } },
  } })
  expect(planItem.parts.p).toBe(false)
  expect(planItem.teaching.sampleIds).toEqual([])
  expect(() => includeCause(state, { ...context, className: '其他班' }, attempt)).toThrow()
  const saved = { ...state, draft: { ...state.draft!, plan: result.plan } }
  expect(includeCause(saved, context, attempt, '9:8').changed).toBe(false)
  expect(causeLocation({ causeView: 'cross' })).toEqual({ causeView: 'cross' })
  expect(causeLocation({})).toEqual({ causeView: 'steps', step: '' })
  expect(causeLocation({ causeView: 'cross', step: 'step-x' })).toEqual({ causeView: 'steps', step: 'step-x' })
  expect(['overview', 'analysis', 'causes', 'lesson'].every(sharesClass)).toBe(true)
  expect(suggestedQuestions([{ class_rate: .5999 }, { class_rate: .6 }])).toEqual([{ class_rate: .5999 }])
  const rows = ['Q1', 'Q2'].map((questionId, i) => ({
    questionId, rate: i ? .25 : .5, structure: { full: 0, zero: 0, partial: 3, resolved: 3 },
    primaryType: null, questionType: null, combinedGroup: false,
  }))
  const students = [1, 2, 3].map(student_id => ({
    ...panelStudent, student_id, student_name: '合成样本' + student_id, ungraded_count: 0, failed_count: 0,
    items: rows.map(({ questionId }) => ({
      ...panelItem, question_id: questionId, max_score: 4, score_awarded: 2, score_status: 'ai_ready' as const,
      review_item_id: questionId + '-' + student_id, alternative_solution_detected: student_id === 1,
    })),
  }))
  const fact = { student_id: 1, question_id: 'Q1', score: 2, max_score: 4, kind: '机制甲', step: 0,
    goal: '', skill: { key: 'step-x', label: '步骤甲' }, group: 0, title: '', ink: '', refs: [], note: '' }
  const facts = [fact, { ...fact, student_id: 2 }, { ...fact, question_id: 'Q2', kind: '机制乙' }]
  const source = { facts, statuses: [{ ...fact, student_id: 3, state: 'unfinished' as const }], history: [] }
  const scoped = currentFindings(source, rows, students)
  expect(scoped.statuses.get('Q1')?.get('unfinished')?.length).toBe(1)
  expect(scoped.statuses.get('Q2')?.get('missing')?.length).toBe(2)
  expect(currentFindings({ ...source, facts: [{ ...fact, score: 1 }] }, rows, students).facts).toHaveLength(0)
  expect(guideFor([], rows).question?.questionId).toBe('Q2')
  expect(guideFor(facts.slice(0, 2), rows).link).toEqual({ causeView: 'mechanisms', mechanism: '机制甲' })
  const read = vi.spyOn(api, 'getOverviewFindings').mockResolvedValue(source)
  const onOpenCause = vi.fn(), onDiagnose = vi.fn()
  const root = document.createElement('div')
  const app = createApp(Guide, { sessionId: 9876, sessionName: '合成考试', scope: null, students, rows, onOpenCause, onDiagnose })
  try {
    app.mount(root)
    await vi.waitFor(() => expect(root.querySelector('.guide__cards')?.textContent).toContain('步骤甲'))
    const cards = root.querySelectorAll('article')
    expect(cards).toHaveLength(3)
    cards[0]!.querySelector('button')!.click()
    cards[1]!.querySelector('button')!.click()
    expect(onOpenCause).toHaveBeenCalledWith({ causeView: 'steps', step: 'step-x' })
    expect(onDiagnose).toHaveBeenCalledWith('Q1')
    expect(cards[2]!.querySelectorAll('button')).toHaveLength(2)
  } finally {
    app.unmount()
    read.mockRestore()
  }
}

function checkClassroomPresentation() {
  const root = document.createElement('div')
  const style = document.createElement('style')
  document.head.append(style)
  document.body.append(root)
  const context = {
    clearRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn(),
  }
  const getContext = vi.spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(context as unknown as CanvasRenderingContext2D)
  class Observer {
    constructor(private readonly resized: () => void) {}
    observe() { this.resized() }
    disconnect() {}
  }
  for (const name of ['player.css', 'player_dom.js', 'player.js']) {
    const source = readFileSync(resolve('..', 'backend', 'review_lessons', 'assets', name), 'utf8')
    if (name.endsWith('.css')) style.textContent = source
    else new Function('window', 'document', 'ResizeObserver', source)(window, document, Observer)
  }
  const example = { label: '错卷样本', image: 'sample', answer_html: '合成错答',
    frames: [{ label: '①②', tone: 'danger', rect: [.2, .2, .4, .3] }],
    marks: [{ step: 1, label: '①', tone: 'danger', brief: '漏写依据', boxes: [[.2, .2, .4, .3]] },
      { step: 2, label: '②', tone: 'warning', brief: '分母看不清', boxes: [[.2, .2, .4, .3]] }] }
  const item = { id: 'Q1', label: '1（1）', subquestion: true, distribution: [], wrong_answers: [], diagnosis: [{ label: '第 1 步', met: 2, total: 4, first: 2 }],
    causes: [{ title: '漏写等量条件', count: 2, example: '直接列式' }],
    first_total: 2, samples: { wrong: [example, { ...example, label: '第二份合成错卷' }],
      comparison: [{ ...example, label: '满分卷', image: '', answer_html: '合成对照卷', frames: [], marks: [] }] },
    answer_html: '参考值甲', solution: [{ label: '第 1 步', html: ['规范步骤甲'] }] }
  const second = { ...item, id: 'Q1(P2)', label: '1（2）', causes: [], answer_html: '参考值乙',
    solution: [{ label: '第 1 步', html: ['规范步骤乙'] }] }
  const choice = { ...item, id: 'Q2', label: '2', subquestion: false, diagnosis: [], correct_answer_html: 'C', correct: 3,
    distribution: [{ answer_html: 'C', count: 3, correct: true },
      { answer_html: 'A', count: 1, correct: false, tag: '漏检验分母', explanation: '直接代入' }],
    answer_html: 'C', solution: [{ label: '第 1 步', html: ['选项检验过程'] }] }
  const card = { id: 'Q1', label: '1', tier: '精讲', kind: 'solution', rate: .4, stem_html: '合成题干',
    stems: [], figures_q: [], figures_a: [], items: [item, second],
    variants: [{ label: '同关键步骤', stem_html: '变式题干', answer_html: '变式答案' }] }
  const deck = {
    view: 'themes' as const, title: '合成考试', class_name: '合成班级', revision: 1,
    blocks: [{ id: 'supplement', title: '补充题', kind: 'supplement', cards: ['Q1', 'Q2'] }],
    cards: { Q1: card, Q2: { ...card, id: 'Q2', label: '2', kind: 'choice', items: [choice] } },
    opening: { stats: { present: 4 }, praise: [{ label: '另解亮点', names: [], count: 1 }], agenda: [] },
    theme_diagnosis: { themes: [{ title: '条件遗漏', questions: ['1', '2'], count: 1, names: ['合成姓名（合成班级）'] }] },
    recap: { corrections: [{ question: '1', parts: ['1（1）', '1（2）'] }] },
    assets: { sample: 'data:image/png;base64,AA==' },
  }
  const { LessonPlayer } = window as unknown as {
    LessonPlayer: { mount(host: HTMLElement, input: typeof deck, options: { mode: 'classroom' | 'embedded' }): { destroy(): void } }
  }
  const player = LessonPlayer.mount(root, deck, { mode: 'classroom' })
  const inline = document.createElement('div')
  document.body.append(inline)
  const inlinePlayer = LessonPlayer.mount(inline, deck, { mode: 'embedded' })
  const press = (key: string) => document.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))
  const click = (label: string) => {
    const button = [...root.querySelectorAll<HTMLButtonElement>('button')]
      .find(node => node.textContent === label && !node.hidden)
    expect(button?.textContent).toBe(label)
    button!.click()
  }
  const ink = root.querySelector<HTMLCanvasElement>('canvas')!
  Object.defineProperty(ink, 'setPointerCapture', { value: vi.fn() })
  vi.spyOn(ink, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 200, 200))
  const touch = (type: string, position: number) => {
    const event = new MouseEvent(type, { clientX: position, clientY: position, bubbles: true, cancelable: true })
    Object.defineProperties(event, { pointerId: { value: 7 }, pointerType: { value: 'touch' } })
    ink.dispatchEvent(event)
    return event.defaultPrevented
  }
  try {
    expect(root.textContent).toContain('另解亮点1 人')
    expect(root.textContent).not.toContain('合成姓名')
    press('PageDown')
    expect(root.textContent).toContain('本场通病诊断')
    expect(root.textContent).toContain('第 1、2 题 · 涉及 1 人')
    expect(root.textContent).toContain('合成姓名（合成班级）')
    press('PageDown')
    expect(root.textContent).toContain('看病灶')
    expect(root.textContent).toContain('当前小问 （1）')
    expect(root.textContent).toContain('漏写等量条件')
    expect(root.textContent).not.toContain('合成姓名')
    expect(root.innerHTML).not.toContain('参考值甲')
    click('画笔')
    click('红笔')
    expect(getComputedStyle(ink).touchAction).toBe('none')
    expect(touch('pointerdown', 10)).toBe(true)
    expect(touch('pointermove', 30)).toBe(true)
    touch('pointerup', 30)
    expect(context.stroke).toHaveBeenCalled()
    click('画笔')
    expect(getComputedStyle(ink).pointerEvents).toBe('none')
    press('ArrowRight')
    expect(root.textContent).toContain('看真卷 · 找茬对比')
    expect(root.textContent).toContain('合成题干')
    expect(root.textContent).toContain('合成对照卷')
    expect(root.querySelector('.lp-sample-pair')).not.toBeNull()
    expect(root.textContent).not.toContain('漏写依据')
    click('样本 2')
    expect(root.textContent).toContain('第二份合成错卷')
    click('对照卷')
    expect(root.textContent).not.toContain('合成对照卷')
    click('对照卷')
    expect(root.textContent).toContain('合成对照卷')
    click('步骤红框与批注')
    expect(root.textContent).toContain('漏写依据')
    expect(root.querySelectorAll('.lp-mark')).toHaveLength(1)
    expect(root.querySelector('.lp-mark')?.textContent).toBe('①②')
    expect(root.textContent).toContain('② 待核')
    expect(root.textContent).toContain('分母看不清')
    press(' ')
    expect(root.textContent).toContain('落通法 · 明规范')
    expect(root.querySelector('.lp-answer-box')?.textContent).toContain('参考值甲')
    expect(root.textContent).toContain('规范步骤甲')
    expect(root.textContent).not.toContain('规范步骤乙')
    click('当堂变式题')
    expect(root.textContent).toContain('变式题干')
    expect(root.textContent).not.toContain('变式答案')
    click('显示答案')
    expect(root.textContent).toContain('变式答案')
    press('Escape')
    expect(root.querySelector('.lp-variation')).toBeNull()
    context.clearRect.mockClear()
    context.stroke.mockClear()
    press('PageDown')
    expect(root.textContent).toContain('当前小问 （2）')
    expect(root.textContent).toContain('看病灶')
    expect(context.clearRect).toHaveBeenCalled()
    expect(context.stroke).not.toHaveBeenCalled()
    press('PageUp')
    expect(root.textContent).toContain('落通法 · 明规范')
    press('ArrowLeft')
    expect(root.textContent).toContain('看真卷 · 找茬对比')
    expect(root.textContent).not.toContain('漏写依据')
    click('（2）')
    press('PageDown')
    press('PageDown')
    expect(root.textContent).toContain('规范步骤乙')
    expect(root.textContent).not.toContain('规范步骤甲')
    press('PageDown')
    expect(root.textContent).toContain('正确答案C· 答对 3 人')
    expect(root.textContent).toContain('漏检验分母')
    expect(root.querySelector('.lp-bar-correct .lp-track-correct')).not.toBeNull()
    press('PageDown')
    expect(root.textContent).toContain('选项检验过程')
    expect(root.textContent).not.toContain('看真卷')
    press('PageDown')
    expect(root.textContent).toContain('订正清单')
    expect(root.textContent).not.toContain('条件遗漏')
  } finally {
    player.destroy()
    inlinePlayer.destroy()
    getContext.mockRestore()
    root.remove()
    inline.remove()
    style.remove()
    const globals = window as unknown as Record<string, unknown>
    for (const key of ['LessonPlayer', 'LessonPlayerDOM', '__lpStack']) delete globals[key]
  }
}

vi.mock('../api/review', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api/review')>(),
  fetchReviewRubric: vi.fn(),
  fetchCropLayout: vi.fn(),
  fetchReviewItems: vi.fn(),
  confirmReviewItem: vi.fn(),
}))

vi.mock('../api/template-regions', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api/template-regions')>(),
  fetchRegionWorkspace: vi.fn(),
}))

const media = {
  crop_url: '/api/crop',
  original_front_url: '/api/front',
  original_back_url: '/api/back',
}

const item: ReviewItem = {
  session_id: 7,
  result_id: 11,
  detail_id: 21,
  question_id: 'Q1',
  student_code: 'S001',
  student_name: '测试学生',
  class_name: '七年级一班',
  score_awarded: 3,
  max_score: 5,
  deduction_reason: '步骤不完整',
  error_category: '需复核',
  error_summary: '缺少关键关系式',
  confidence_score: 72,
  needs_review: true,
  candidate_scores: [{ score: 2.5, confidence: 0.6, reason: '另一种判定' }],
  metadata: { evidence_steps: ['写出变量'], missing_steps: ['列出关系式'] },
  media,
}

const rubricSection: ReviewRubricSection = {
  question_id: 'Q1',
  parent_question_id: 'Q1',
  question_type: 'comprehensive',
  max_score: 5,
  knowledge_labels: ['一次函数'],
  points: [{
    part_id: 'Q1',
    part_label: '整题',
    step_id: 'S1',
    core_goal: '列出正确关系式',
    score: 3,
    standard_answer: 'y = 2x + 1',
    accepted_answers: ['y=2x+1'],
    match_rule: '按关键步骤评分',
    required_elements: ['定义变量', '列出等量关系'],
    deduction_rules: ['漏写结论扣 1 分'],
    answer_only_max_score: 1,
    require_final_answer: true,
    final_answer_rule: '必须写出最终解析式',
    process_required: true,
  }],
}

// 成绩抽屉逐题改分：解答题带可分步评分标准、AI 步骤分齐全。
const panelItem: ResultsCenterItem = {
  review_item_id: 'review-1',
  question_id: 'Q2',
  score_awarded: 3,
  max_score: 6,
  score_status: 'ai_review',
  score_source: 'ai',
  confidence_score: null,
  needs_review: true,
  review_reason: null,
  result_id: 11,
  detail_id: 21,
}

const panelReviewItem: ReviewItem = {
  session_id: 7,
  review_item_id: 'review-1',
  revision: 4,
  student_id: 3,
  result_id: 11,
  detail_id: 21,
  question_id: 'Q2',
  student_code: 'S002',
  student_name: '学生丙',
  class_name: '七年级一班',
  score_awarded: 3,
  max_score: 6,
  deduction_reason: '移项时漏写负号',
  error_category: null,
  error_summary: null,
  confidence_score: null,
  needs_review: true,
  score_status: 'ai_review',
  candidate_scores: [],
  metadata: {
    step_assessments: [
      { part_id: 'Q2', step_id: 'S1', score_awarded: 3, achievement: 'full',
        evidence_box: { page: 'front', x: .2, y: .2, w: .4, h: .1 } },
      { part_id: 'Q2', step_id: 'S2', score_awarded: 0, achievement: 'none',
        brief: '结果未达成', missing_or_error: '移项时漏写负号',
        evidence_box: { page: 'front', x: .2, y: .4, w: .4, h: .1 } },
    ],
  },
  media: { ...media, crop_layout_url: '/api/layout' },
}

const panelRubric: ReviewRubricSection = {
  question_id: 'Q2',
  parent_question_id: 'Q2',
  question_type: 'comprehensive',
  max_score: 6,
  knowledge_labels: [],
  points: ['S1', 'S2'].map((stepId) => ({
    part_id: 'Q2',
    part_label: '整题',
    step_id: stepId,
    core_goal: stepId === 'S1' ? '列出关系式' : '求出结果',
    score: 3,
    standard_answer: '标准解法',
    accepted_answers: [],
    match_rule: '按关键步骤评分',
    required_elements: [],
    deduction_rules: [],
    answer_only_max_score: null,
    require_final_answer: null,
    final_answer_rule: '',
    process_required: true,
  })),
}

const panelStudent: ResultsCenterStudent = {
  student_id: 3,
  student_code: 'S002',
  student_name: '学生丙',
  class_name: '七年级一班',
  pinyin_initials: '',
  pinyin_full: '',
  current_score: 3,
  max_score: 6,
  ungraded_count: 0,
  failed_count: 0,
  needs_review_count: 1,
  status: 'needs_review',
  items: [panelItem],
}

const panelResults: ResultsCenterResponse = {
  session_id: 7,
  session_name: '测试考试',
  summary: {
    student_count: 1,
    complete_student_count: 0,
    average_sample_count: 0,
    average_score: null,
    highest_score: null,
    lowest_score: null,
    max_score: 6,
    ungraded_item_count: 0,
    failed_item_count: 0,
    needs_review_item_count: 1,
    ai_ready_item_count: 0,
    teacher_final_item_count: 0,
  },
  questions: [{
    question_id: 'Q2',
    max_score: 6,
    total_count: 1,
    ungraded_count: 0,
    failed_count: 0,
    needs_review_count: 1,
    ai_ready_count: 0,
    teacher_final_count: 0,
    average_score: 3,
  }],
  students: [panelStudent],
}

const panelWorkspace: RegionWorkspace = {
  session_id: 7,
  template: {
    session_id: 7,
    template_id: 1,
    template_fingerprint: 'fingerprint',
    first_page_role: 'front',
    pages: {
      front: { url: '/api/sessions/7/template/pages/front', width: 100, height: 100 },
      back: { url: '/api/sessions/7/template/pages/back', width: 100, height: 100 },
    },
    is_confirmed: true,
    regions_snapshot_pending: false,
  },
  formal_regions: [],
  draft: { status: 'missing', revision: 0, regions: [], needs_template_check: false },
  automatic_candidates: [],
  manual_question_options: [],
  issues: [],
  template_ready: true,
}

async function mountPaperPanel(pinia: ReturnType<typeof createPinia>, items = [panelItem]) {
  const host = document.createElement('div')
  const saved = vi.fn()
  const app = createApp(StudentPaperPanel, {
    sessionId: 7,
    results: panelResults,
    student: panelStudent,
    items,
    editable: true,
    onSaved: saved,
  })
  app.use(pinia)
  app.mount(host)
  await nextTick()
  return { app, host, saved }
}

async function mountInspector(items: ReviewItem[] = [item]) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const queue = useReviewQueueStore(pinia)
  if (items[0] && !items[0].needs_review) {
    queue.setScope('all')
  }
  queue.$patch({
    questions: [{
      question_id: 'Q1',
      question_type: 'comprehensive',
      total_count: items.length,
      needs_review_count: items.filter((candidate) => candidate.needs_review).length,
      max_score: 5,
    }],
  })
  queue.selectQuestion('Q1')
  queue.replaceItems(items, items[0]?.detail_id)
  const host = document.createElement('div')
  const confirmed = vi.fn()
  const app = createApp(ReviewScoringInspector, {
    onConfirmed: confirmed,
  })
  app.use(pinia)
  app.mount(host)
  await vi.waitFor(() => expect(fetchReviewRubric).toHaveBeenCalledWith(7, 'Q1', expect.any(AbortSignal)))
  // 共享评分标准缓存的多步异步链需要一次宏任务才能完全落回组件状态。
  await new Promise((resolve) => setTimeout(resolve, 0))
  await nextTick()
  return { app, host, pinia, confirmed }
}

function scoreInput(host: HTMLElement): HTMLInputElement {
  return host.querySelector<HTMLInputElement>('[data-testid="teacher-score"]')!
}

async function submitScore(host: HTMLElement, value: string): Promise<void> {
  const input = scoreInput(host)
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
  host.querySelector<HTMLButtonElement>('[data-testid="confirm-single"]')!.click()
}

describe('review scoring inspector', () => {

  it('does not silently restore AI points when the teacher total differs', async () => {
    vi.mocked(fetchReviewRubric).mockResolvedValue({ ...rubricSection,
      points: [{ ...rubricSection.points[0]!, score: 5 }] })
    const { app, host } = await mountInspector([{ ...item, review_item_id: 'batch:1:Q1',
      metadata: { step_assessments: [{ part_id: 'Q1', step_id: 'S1', score_awarded: 5 }] } }])
    await vi.waitFor(() => expect(host.textContent).toContain('AI 步骤分与总分不一致'))
    expect(host.querySelector<HTMLInputElement>('.review-quick-score input')?.value).toBe('')
    expect(host.querySelector('.review-rubric-point__state')?.textContent).toContain('待评分')
    expect(host.querySelector<HTMLButtonElement>('[data-testid="scoring-footer"] button')!.disabled).toBe(true)
    app.unmount()

    const written = await mountInspector([{ ...item, review_item_id: 'batch:2:Q1', score_awarded: 3,
      metadata: { step_assessments: [{ part_id: 'Q1', step_id: 'S1', score_awarded: 5 }],
        presentation_deduction: 2, equation_check: { setup: 'missing', setup_evidence: 'x+y=13',
          conclusion: 'missing', conclusion_evidence: 'x=8, y=5', deduction: 2 } } }])
    expect(written.host.textContent).toContain('另扣书写分 2 分')
    expect(written.host.textContent).toContain('设元缺失 · x+y=13')
    expect(written.host.textContent).toContain('答句缺失 · x=8, y=5')
    expect(written.host.textContent).not.toContain('AI 步骤分与总分不一致')
    expect(scoreInput(written.host).value).toBe('3')
    written.app.unmount()

    const slip = await mountInspector([{ ...item, review_item_id: 'batch:4:Q1', score_awarded: 4,
      metadata: { step_assessments: [{ part_id: 'Q1', step_id: 'S1', score_awarded: 5 }],
        presentation_deduction: 1, clerical_slip: true } }])
    await vi.waitFor(() => expect(slip.host.textContent).toContain('局部笔误已扣 1 分'))
    expect(slip.host.textContent).not.toContain('AI 步骤分与总分不一致')
    expect(scoreInput(slip.host).value).toBe('4')
    slip.app.unmount()

    const checked = await mountInspector([{ ...item, review_item_id: 'batch:3:Q1', score_awarded: 4,
      metadata: { step_assessments: [{ part_id: 'Q1', step_id: 'S1', score_awarded: 5 }],
        presentation_deduction: 1, equation_check: { conclusion: 'not_applicable',
          verification: 'missing', verification_evidence: 'x=2', deduction: 1 } } }])
    expect(checked.host.textContent).toContain('结果未得分，不扣答句分')
    expect(checked.host.textContent).toContain('验根缺失 · x=2')
    expect(checked.host.textContent).toContain('另扣专项分 1 分')
    checked.app.unmount()

    const row: ConfigEditorRow = {
      row_id: 'Q6-S1', question_id: 'Q6', part_id: 'Q6', part_label: '整题', step_id: 'S1',
      question_type: 'proof', response_mode: 'process_required', score: 5, core_goal: '证明全等',
      standard_answer: '由三边相等得全等', accepted_answers: [], match_rule: '', answer_only_max_score: 1,
      require_final_answer: false, required_elements: [], deduction_rules: [], part_deduction_rules: [],
      final_answer_rule: '', equation_policy: null,
    }
    const edits: ConfigEditorEdit[] = []
    const table = createApp(RubricEditorTable, { rows: [row], totalScore: 5,
      onEdit: (edit: ConfigEditorEdit) => edits.push(edit) })
    const root = document.createElement('div')
    document.body.append(root)
    table.mount(root)
    root.querySelector<HTMLButtonElement>('.rubric-part__reference')!.click()
    await nextTick()
    root.querySelector<HTMLButtonElement>('[aria-label="编辑参考解答与小问规则"]')!.click()
    await nextTick()
    expect(root.textContent).toContain('只在结果算对后检查')
    expect(edits).toHaveLength(0)
    root.querySelector<HTMLInputElement>('[data-edit-field="require_setup"] input')!.click()
    await nextTick()
    expect(edits[edits.length - 1]).toMatchObject({ row_id: row.row_id, equation_policy: {
      kind: 'general', require_setup: true, require_conclusion: false, require_verification: false,
    } })
    table.unmount()
    root.remove()
  })

  beforeEach(() => {
    document.body.innerHTML = ''
    clearReviewRubrics()
    vi.clearAllMocks()
    vi.mocked(fetchReviewRubric).mockResolvedValue(rubricSection)
    vi.mocked(fetchReviewItems).mockResolvedValue([item])
    vi.mocked(confirmReviewItem).mockResolvedValue({
      updated_details: 1,
      updated_results: 1,
    })
  })

  it('saves step scores with the current revision from the student paper panel', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    resetRegionWorkspaceCache()
    const savedSteps = [
      { part_id: 'Q2', step_id: 'S1', max_score: 3, score_awarded: 3 },
      { part_id: 'Q2', step_id: 'S2', max_score: 3, score_awarded: 2, learning_impact: 'local' },
    ]
    const confirmedItem: ReviewItem = { ...panelReviewItem, revision: 5, needs_review: false,
      score_status: 'teacher_final', score_awarded: 5, teacher_locked: true,
      metadata: { ...panelReviewItem.metadata, teacher_review: { revision: 5, steps: savedSteps } },
    }
    let storedItem = panelReviewItem
    vi.mocked(fetchCropLayout).mockResolvedValue([
      { page: 'front', x: 0, y: 0, w: 1, h: 1, left: 0, top: 0, width: 1, height: 1 },
    ])
    vi.mocked(fetchRegionWorkspace).mockResolvedValue(panelWorkspace)
    vi.mocked(fetchReviewItems).mockImplementation(async (_, questionId) => questionId === 'Q2' ? [storedItem] : [])
    vi.mocked(fetchReviewRubric).mockResolvedValue(panelRubric)
    let resolveConfirmation: ((value: ReviewConfirmResponse) => void) | undefined
    vi.mocked(confirmReviewItem).mockImplementationOnce(() => new Promise(resolve => { resolveConfirmation = resolve }))
    const { app, host, saved } = await mountPaperPanel(pinia, [panelItem, {
      ...panelItem, question_id: 'Q3', review_item_id: 'review-2',
    }])
    host.querySelector<HTMLElement>('.paper-list__row')!.click()
    const stepInputs = await vi.waitFor(() => {
      const found = host.querySelectorAll<HTMLInputElement>('.paper-rubric-point__input input')
      expect(found).toHaveLength(2)
      return found
    })
    expect(stepInputs[0]!.value).toBe('3')
    expect(host.querySelector('.paper-steps')?.textContent).toContain('②')
    expect(host.querySelector('.paper-steps')?.textContent).toContain('移项时漏写负号')
    expect(host.textContent).not.toContain('结果未达成')
    // 对照卷面批注不切走裁图，点得分框也不能改写教师草稿。
    await vi.waitFor(() => expect(host.querySelector('.smp-tag[data-tone="success"]')?.textContent).toBe('① 3 分'))
    host.querySelector<HTMLButtonElement>('.paper-steps button')!.click()
    await nextTick()
    expect(host.querySelector('.paper-question .smp-box.is-active')?.getAttribute('data-tone')).toBe('danger')
    host.querySelector<HTMLButtonElement>('.smp-tag[data-tone="success"]')!.click()
    await nextTick()
    expect(host.querySelector('.paper-question .smp-box.is-active')?.getAttribute('data-tone')).toBe('success')
    expect(stepInputs[1]!.value).toBe('0')
    stepInputs[1]!.value = '2'
    stepInputs[1]!.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
    const drafts = useReviewDraftStore(pinia)
    const draft = Object.values(drafts.drafts).find(value => value.questionId === 'Q2')!
    drafts.updateStep(draft.key, 1, { learningImpact: 'local', impactExplicit: true })
    await nextTick()
    const saveButton = [...host.querySelectorAll<HTMLButtonElement>('.paper-list__actions button')]
      .find((button) => button.textContent?.trim() === '保存')!
    saveButton.click()

    await vi.waitFor(() => expect(confirmReviewItem).toHaveBeenCalledTimes(1))
    const calls = vi.mocked(confirmReviewItem).mock.calls
      .filter(([sessionId, questionId]) => sessionId === 7 && questionId === 'Q2')
    expect(calls).toHaveLength(1)
    expect(calls[0]![2]).toEqual({
      review_item_id: 'review-1',
      expected_revision: 4,
      student_id: 3,
      result_id: 11,
      detail_id: 21,
      score_awarded: 5,
      step_scores: [
        { part_id: 'Q2', step_id: 'S1', score_awarded: 3, teacher_note: null, carried_error_from: null },
        { part_id: 'Q2', step_id: 'S2', score_awarded: 2, teacher_note: null, carried_error_from: null, learning_impact: 'local' },
      ],
    })
    const rows = host.querySelectorAll<HTMLButtonElement>('.paper-list__row')
    rows[1]!.click()
    await vi.waitFor(() => expect(fetchReviewItems).toHaveBeenCalledWith(7, 'Q3', { scope: 'all' }))
    storedItem = confirmedItem
    resolveConfirmation!({ updated_details: 1, updated_results: 1 })
    await vi.waitFor(() => expect(drafts.drafts[draft.key]).toBeUndefined())
    expect(saved).not.toHaveBeenCalled()
    rows[0]!.click()
    await vi.waitFor(() => {
      const reopenedStep = host.querySelectorAll<HTMLInputElement>('.paper-rubric-point__input input')[1]
      expect(reopenedStep?.value).toBe('2')
      expect(host.querySelector('.paper-steps')?.textContent).toContain('2 / 3')
      expect(host.querySelector('.smp-tag[data-tone="danger"]')?.textContent).toContain('移项时漏写负号')
      expect(host.querySelector('.smp-box.is-active')).toBeNull()
      expect(host.querySelector('.paper-steps')?.textContent).toContain('移项时漏写负号')
      expect(drafts.drafts[draft.key]?.baseRevision).toBe(5)
    })
    app.unmount()
    drafts.reset()
    const reopened = drafts.ensureDraft(confirmedItem)
    expect(reopened.stepScores?.[1]?.learningImpact).toBe('local')
    drafts.updateStep(reopened.key, 1, { scoreText: '3' })
    drafts.updateStep(reopened.key, 1, { scoreText: '0' })
    expect(reopened.stepScores?.[1]?.learningImpact).toBeUndefined()
    checkClassroomPresentation()
    await checkResultsGuidance()
    // 从机制排行打开对应题目，跨题和跨考人数有重叠时保持去重总数。
    const { default: CauseRanking } = await import('../components/results-center/CauseRanking.vue')
    const inspect = vi.fn()
    const el = document.createElement('div')
    const theme = {
      key: '计算与化简|符号与变向失误', category: '计算与化简', theme: '符号与变向失误',
      student_count: 2, repeat_count: 1, within_count: 1, earlier_count: 1, earlier_only_count: 0,
      questions: [{ question_id: 'Q2', count: 2 }], manifestations: [], students: [],
    }
    const ranking = createApp(CauseRanking, {
      categories: [{ category: theme.category, student_count: 2, themes: [theme,
        ...['未作答/全部作废', '做了一半没做完', '仅有错答，过程原因未明'].map(label => ({ ...theme, theme: label, key: label })),
      ] }],
      onInspect: inspect,
    })
    ranking.mount(el)
    try {
      expect(el.querySelector('.entry')?.textContent).toContain('跨题 1 人 · 跨考 1 人')
      expect(el.querySelector('.entry .repeated')?.textContent).toBe('1')
      expect(el.querySelectorAll('.entry')).toHaveLength(1)
      expect(el.querySelectorAll('.answer-states button')).toHaveLength(3)
      el.querySelector<HTMLButtonElement>('.distribution .single')!.click()
      expect(inspect).toHaveBeenCalledWith(theme, 'Q2')
    } finally {
      ranking.unmount()
    }
  })

  it('keeps the selected student and preserves newer edits during confirmation', async () => {
    const second = { ...item, result_id: 12, detail_id: 22, student_code: 'S002', student_name: '学生乙', score_awarded: 1 }
    let resolveConfirmation: ((value: ReviewConfirmResponse) => void) | undefined
    vi.mocked(confirmReviewItem).mockImplementation(() => new Promise((resolve) => {
      resolveConfirmation = resolve
    }))
    const { app, host, pinia, confirmed } = await mountInspector([item, second])
    const queue = useReviewQueueStore(pinia)
    const drafts = useReviewDraftStore(pinia)
    const draftKey = 'review-item:7:Q1:21'
    await submitScore(host, '4')
    expect(confirmReviewItem).toHaveBeenCalledTimes(1)

    queue.selectDetail(22)
    await nextTick()
    resolveConfirmation!({ updated_details: 1, updated_results: 1 })

    await vi.waitFor(() => expect(confirmed).toHaveBeenCalledTimes(1))
    expect(confirmed.mock.calls[0]![1]()).toBe(false)
    expect(document.body.querySelectorAll('[data-testid="review-feedback-toast"]')).toHaveLength(0)
    expect(drafts.drafts[draftKey]).toBeUndefined()
    expect(queue.selectedDetailId).toBe(22)
    expect(queue.currentItem).toMatchObject({ detail_id: 22, score_awarded: 1, needs_review: true })
    expect(scoreInput(host).value).toBe('1')
    expect(fetchReviewItems).not.toHaveBeenCalled()

    // Reopen the saved answer with its new revision and submit another edit.
    queue.replaceItems([{ ...item, revision: 1, score_awarded: 4 }, second])
    queue.selectDetail(21)
    await nextTick()
    await submitScore(host, '2')
    expect(confirmReviewItem).toHaveBeenCalledTimes(2)
    // A newer change in the shared draft can restore the pre-submit score.
    drafts.updateScore(draftKey, '4')
    resolveConfirmation!({ updated_details: 1, updated_results: 1 })

    await vi.waitFor(() => expect(confirmed).toHaveBeenCalledTimes(2))
    expect(drafts.drafts[draftKey]).toMatchObject({ scoreText: '4', dirty: true })
    expect(scoreInput(host).value).toBe('4')
    app.unmount()
  })

  it('keeps a reused detail unchanged and reopens an editable draft for the submitted answer', async () => {
    let resolveConfirmation: ((value: ReviewConfirmResponse) => void) | undefined
    vi.mocked(confirmReviewItem).mockImplementation(() => new Promise((resolve) => {
      resolveConfirmation = resolve
    }))
    const { app, host, pinia, confirmed } = await mountInspector()
    const queue = useReviewQueueStore(pinia)
    const drafts = useReviewDraftStore(pinia)
    const draftKey = 'review-item:7:Q1:21'
    await submitScore(host, '4')
    expect(confirmReviewItem).toHaveBeenCalledTimes(1)

    const reusedDetail = {
      ...item,
      session_id: 8,
      result_id: 81,
      question_id: 'Q2',
      score_awarded: 1,
      student_name: '另一考试学生',
    }
    queue.selectQuestion('Q2')
    queue.replaceItems([reusedDetail], reusedDetail.detail_id)
    await nextTick()
    resolveConfirmation!({ updated_details: 1, updated_results: 1 })

    await vi.waitFor(() => expect(confirmed).toHaveBeenCalledTimes(1))
    expect(confirmed.mock.calls[0]![1]()).toBe(false)
    expect(document.body.querySelectorAll('[data-testid="review-feedback-toast"]')).toHaveLength(0)
    expect(drafts.drafts[draftKey]).toBeUndefined()
    expect(queue.currentItem).toMatchObject({
      session_id: 8,
      question_id: 'Q2',
      detail_id: 21,
      score_awarded: 1,
      needs_review: true,
    })
    expect(scoreInput(host).value).toBe('1')
    expect(fetchReviewItems).not.toHaveBeenCalled()

    const reopenedItem = { ...item, revision: 1, score_awarded: 4 }
    queue.selectQuestion('Q1')
    queue.replaceItems([reopenedItem], reopenedItem.detail_id)
    await nextTick()
    await submitScore(host, '5')
    expect(confirmReviewItem).toHaveBeenCalledTimes(2)

    queue.selectQuestion('Q2')
    queue.replaceItems([reusedDetail], reusedDetail.detail_id)
    await nextTick()
    queue.selectQuestion('Q1')
    queue.replaceItems([reopenedItem], reopenedItem.detail_id)
    await nextTick()
    resolveConfirmation!({ updated_details: 1, updated_results: 1 })

    await vi.waitFor(() => expect(confirmed).toHaveBeenCalledTimes(2))
    expect(confirmed.mock.calls[1]![1]()).toBe(false)
    const currentInput = scoreInput(host)
    expect(currentInput.disabled).toBe(false)
    currentInput.value = '2'
    currentInput.dispatchEvent(new Event('input', { bubbles: true }))
    expect(drafts.drafts[draftKey]).toMatchObject({ scoreText: '2', dirty: true })

    queue.selectQuestion('Q2')
    queue.replaceItems([reusedDetail], reusedDetail.detail_id)
    await nextTick()
    queue.selectQuestion('Q1')
    queue.replaceItems([reopenedItem], reopenedItem.detail_id)
    await nextTick()
    expect(scoreInput(host).value).toBe('2')
    expect(confirmReviewItem).toHaveBeenCalledTimes(2)
    app.unmount()
  })

})
