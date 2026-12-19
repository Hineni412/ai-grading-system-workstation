import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick } from 'vue'
import { decodeStepTrace } from '../../../api/step-diagnosis'
import StepTraceGraph from '../StepTraceGraph.vue'
import { seventhBadge, traceBranches, typeBranches } from '../step-trace'
import { draftLimit, draftSummary, fitBreakdown, peerPriority, targetCounts } from '../../question-assembly/assembly-coverage'
import type { StandingTier, TrainingOverviewNode, TrainingOverviewStudent } from '../../../api/training'
import {
  compareFocusNodes, discussionPriority, examSessionCount, focusHeatSteps, focusScore, isFocusStudent, nodeMastery,
  priorityFocusCounts, referenceDifficulty, sortStudentChips, studentChipTitle, studentWeakShares, tierOf,
} from '../model'

type Evidence = TrainingOverviewNode['students'][number]

function target(key: string, students: Evidence[], fields: Partial<TrainingOverviewNode> = {}): TrainingOverviewNode {
  const distribution = { weak: 0, unsteady: 0, stable: 0, insufficient: 0 }
  for (const entry of students) distribution[tierOf(entry.tier)]++
  return {
    knowledge_key: key, display_name: key, kind: 'type', chapter_key: 'chapter', section_key: 'section',
    group_mastery: null, evidence_student_count: students.length, distribution, students, ...fields,
  }
}

function rankedStudent(id: string, percentile: number, rate: number, tier: StandingTier): TrainingOverviewStudent {
  const empty = { weak: 0, unsteady: 0, stable: 0, insufficient: 0, evidence: 0 }
  return {
    student_id: id, student_code: id, student_name: `合成学生 ${id}`, class_id: 'SYN',
    score_rate: rate, score_rate_source: 'current_exam', topics: empty, skills: empty, exam_positions: [],
    standing: { semester: { percentile, tier, rank: 1, ranked_count: 6, exam_count: 3, trend: null, swing: null }, recent: null },
  }
}

const common = target('common', [
  { student_id: '1', mastery: .4, tier: 'weak', focus_priority: 'priority' },
  { student_id: '2', mastery: .6, tier: 'unsteady', focus_priority: 'priority' },
  { student_id: '3', mastery: .8, tier: 'stable' },
  { student_id: '4', mastery: .8, tier: 'stable' },
], { reference_difficulty: 3.8, exam_session_count: 3, group_mastery: .9 })
const hard = target('hard', common.students.map(entry => ({
  ...entry, mastery: .35, tier: 'weak', focus_priority: entry.student_id === '1' ? 'priority' : 'stretch',
})), { reference_difficulty: 5.8, exam_session_count: 1 })

describe('优先讲评', () => {
  it('将中低难常考目标排在压轴低频题之前，精简概览沿用完整数据的排序', () => {
    expect(hard.distribution.weak).toBeGreaterThan(common.distribution.weak)
    expect(nodeMastery(common)).toBeCloseTo(.65)
    expect(focusScore(common)).toBeCloseTo((1 + .45) / 4 * (1 + 2 * (.754 - .65)) * 1.175)
    expect([hard, common].sort(compareFocusNodes)).toEqual([common, hard])
    expect(discussionPriority({ weak: 1, unsteady: 1 }, 4, 3.8, .65, 3)).toBeCloseTo(focusScore(common))
    expect(discussionPriority(undefined, 0, 4, null, 0)).toBe(0)
    const countsForClass = { attempted_loss_student_count: 17, avoidable_loss_count: 8, max_fit_count: 12 }
    expect(targetCounts(countsForClass)).toEqual([17, 8, 12])
    expect(targetCounts()).toEqual(['—', '—', '—'])
    expect(peerPriority(.4, countsForClass, 40)).toBeCloseTo(.5)
    expect(peerPriority(.4, countsForClass, 0)).toBe(.4)
    expect(peerPriority(.4, undefined, 40)).toBe(.4)
    expect(fitBreakdown({ core_count: 9, buffer_count: 3 })).toBe('核心适合 9 人 · 边界缓冲 3 人')
    expect(fitBreakdown({})).toBe('')
    expect(draftLimit('consolidate', 8, false)).toBe(5)
    expect(draftLimit('consolidate', 8, true)).toBe(8)
    expect(draftLimit('reduce_loss', 4, false)).toBe(4)
    expect(draftLimit('stretch', 8, false)).toBe(8)
    expect(draftSummary({ question_ids: [], additions: [], skipped: {}, coverage: {
      covered_count: 13, core_count: 10, buffer_count: 3, avoidable_loss_count: 5, step_count: 8,
    } }, 0)).toContain('整卷去重覆盖 13 人（核心适合 10 人 · 边界缓冲 3 人），其中可能会做却失分 5 人')

    const counts = { common: { weak: 1, unsteady: 1 }, hard: { weak: 1, unsteady: 0 } }
    const summary = [hard, common].map(node => ({ ...node, group_mastery: nodeMastery(node), students: [] }))
    expect(summary.sort((a, b) => compareFocusNodes(a, b, counts)).map(node => node.knowledge_key))
      .toEqual(['common', 'hard'])
    expect(focusScore(summary[0]!, counts)).toBeCloseTo(focusScore(common))
  })

  it('按指数给章节卡片着色，零分最浅且同分同色', () => {
    const stretchOnly = target('stretch', hard.students.map(entry => ({ ...entry, focus_priority: 'stretch' })))
    const tied = { ...common, knowledge_key: 'common-tie' }
    expect(priorityFocusCounts(stretchOnly)).toEqual({ weak: 0, unsteady: 0 })
    expect(focusHeatSteps([stretchOnly, common, hard, tied])).toEqual(new Map([
      ['stretch', 0], ['common', 4], ['hard', 1], ['common-tie', 4],
    ]))
    const deprioritized = { ...common, students: common.students.map(entry =>
      entry.focus_priority ? { ...entry, focus_priority: 'stretch' as const } : entry) }
    expect(focusHeatSteps([deprioritized, hard])).toEqual(new Map([['common', 0], ['hard', 4]]))
  })

  it('优先补弱名牌按位次与得分率排序，同分时全册薄弱占比高者靠后', () => {
    const entries: Evidence[] = [
      { student_id: '1', mastery: .3, tier: 'weak', focus_priority: 'stretch' },
      { student_id: '5', mastery: .4, tier: 'weak', focus_priority: 'priority' },
      { student_id: '2', mastery: .3, tier: 'weak', focus_priority: 'stretch' },
      { student_id: '4', mastery: .3, tier: 'weak', focus_priority: 'stretch' },
      { student_id: '3', mastery: .6, tier: 'unsteady', focus_priority: 'priority', reason: '常考难度 3.8，本学期 2 处失分' },
    ]
    const roster = new Map([
      rankedStudent('1', .2, .35, 'support'), rankedStudent('2', .2, .35, 'support'),
      rankedStudent('3', .78, .8, 'upper'), rankedStudent('4', .94, .91, 'top'), rankedStudent('5', .9, .85, 'top'),
    ].map(student => [student.student_id, student]))
    const shares = studentWeakShares([target('tested', entries), target('other', [
      { student_id: '1', mastery: .3, tier: 'weak' }, { student_id: '2', mastery: .9, tier: 'stable' },
    ])])
    const sorted = sortStudentChips(entries.filter(isFocusStudent), roster, shares)
    expect(sorted.map(entry => entry.student_id)).toEqual(['5', '3', '4', '2', '1'])
    expect(studentChipTitle(sorted[1]!, roster.get('3'))).toContain('中上 · 本学期考试得分率 80% · 优先补弱')
    expect(studentChipTitle(sorted[1]!, roster.get('3'))).toContain('本学期 2 处失分')
  })

  it('旧快照按小问去重，卡点只展示有依据的先修连线', async () => {
    const legacy = target('legacy', [
      { student_id: '1', mastery: .4, tier: 'weak' }, { student_id: '2', mastery: .6, tier: 'unsteady' },
    ], { kind: 'skill', typical_question: { session_id: 1, session_name: '', question_label: '', class_rate: .4, bank_question_id: 1 },
      other_questions: [1, 2, 2].map(id => ({ session_id: id, session_name: '', question_label: '', class_rate: .5 })) })
    expect(examSessionCount(legacy)).toBe(2)
    expect(examSessionCount({ ...legacy, exam_session_count: 0 })).toBe(0)
    expect(referenceDifficulty(legacy)).toBe(4)
    expect(referenceDifficulty({ ...legacy, students: [{ ...legacy.students[0]!, reference_difficulty: 5.2 }] })).toBe(5.2)
    expect(priorityFocusCounts(legacy)).toBeUndefined()
    expect(focusScore(legacy)).toBe(0)
    expect(focusScore(legacy, { legacy: { weak: 1, unsteady: 1 } })).toBeCloseTo(1.45 / 2 * (1 + 2 * (.73 - .5)))
    const low = { ...rankedStudent('1', .2, .35, 'support'), standing: { semester: null, recent: null } }
    const high = { ...low, student_id: '2', score_rate: .84 }
    expect(sortStudentChips(legacy.students, new Map([['1', low], ['2', high]]), new Map())
      .map(entry => entry.student_id)).toEqual(['2', '1'])

    expect(decodeStepTrace(undefined)).toBeUndefined()
    const keys = ['sk_a', 'sk_b', 'sk_c', 'sk_d', 'sk_e']
    const trace = decodeStepTrace({
      nodes: Object.fromEntries(keys.map((key, index) => [key, {
        key, name: key, chapter: '合成章节', volume: [1, 2, 3, 5, 5][index], parents: keys.slice(Math.max(0, index - 1), index),
        observed: index === 1 ? 0 : 3, independent: index === 1 || index === 2 ? 0 : 1,
        carried: 0, uncertain: 0, blank: 0, met: 0, mechanisms: {}, questions: [], repeated_students: [],
      }])),
      paths: { sk_e: Object.fromEntries(keys.map((key, i) => [key,
        { tone: ['hot', 'check', 'ok', 'warn', 'hot'][i], shared: 0 }])) },
    })!
    // 同一学生其他题的失分、无观测先修和已完成节点均不能推断为本题的根因。
    expect(traceBranches(trace, 'sk_e')).toEqual([])
    expect(seventhBadge(trace, 'sk_e')).toBeUndefined()
    const source = { student_id: '1', session_id: 2, question_id: 'Q1', key: 'sk_a',
      mechanism: '符号与变向失误', repeated: true }
    trace.nodes.sk_e!.causes = [source, { ...source, question_id: 'Q2' }, { ...source, key: 'sk_b' },
      { ...source, student_id: '2', key: 'sk_e', repeated: false }]
    expect(traceBranches(trace, 'sk_e').map(b => [b.id, b.count, b.foundation]))
      .toEqual([['sk_a', 1, true], ['sk_e', 1, false]])
    expect(traceBranches(trace, 'sk_e', true)[0]?.count).toBe(2)
    expect(traceBranches(trace, 'sk_e', true)[0]?.mechanism).toBe('符号与变向失误')
    trace.nodes.sk_e!.causes[0]!.pattern = '移项未变号'
    expect(traceBranches(trace, 'sk_e', true)[0]?.mechanism).toBe('符号与变向失误')
    delete trace.nodes.sk_e!.causes[0]!.pattern
    expect(seventhBadge(trace, 'sk_e')?.tone).toBe('hot')
    expect(typeBranches({ trace, chains: {}, types: {}, student_stuck_counts: {}, step_mastery: {
      '1': [{ key: 'sk_e', name: '配方', chapter: '合成章节', volume: 5, status: 'single',
        activities: 1, failed: 1, losses: 1, events: [{ session_id: 2, question_id: 'Q1', lost: true,
          type_keys: ['target'], pages: [], occurred_at: '' }] }],
    } }, 'target')).toMatchObject([{ id: 'sk_a', count: 1, prior: '1' }])
    const host = document.createElement('div')
    const app = createApp({ render: () => h(StepTraceGraph, { trace, root: 'sk_e', selected: 'sk_e' }) })
    app.mount(host)
    try {
      await nextTick()
      expect(host.querySelectorAll('[data-node]')).toHaveLength(3)
      host.querySelectorAll<HTMLButtonElement>('.trace-switch button')[1]!.click()
      await nextTick()
      await nextTick()
      expect(host.textContent).not.toContain('待排查')
      expect(host.querySelectorAll('[data-node]')).toHaveLength(2)
      expect(host.textContent).toContain('符号与变向失误')
    } finally {
      app.unmount()
    }
  })
})
