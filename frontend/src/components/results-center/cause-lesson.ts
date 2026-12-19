import type { Attempt, Selection } from '../../api/cause-analysis'
import { reviewLessonsApi, type LessonState } from '../../api/review-lessons'

// 只调整选中小问的讲评安排和匿名样本。已有的排序、讲解文本和其他题目原样保存。
export function includeCause(state: LessonState, selection: Selection, attempt: Attempt, sampleKey?: string) {
  const { draft, deck } = state
  if (!draft || !deck || draft.session_id !== selection.session || draft.class_name !== selection.className
    || attempt.exam !== selection.session || attempt.state !== 'independent') {
    throw new Error('讲评范围已变化，请重新选择本场作答。')
  }
  if (state.source_changed) throw new Error('成绩已更新，请先在课堂讲评同步成绩，再加入本题。')
  const card = Object.values(deck.cards).find(c => c.items.some(i => i.id === attempt.q))
  const item = card?.items.find(i => i.id === attempt.q)
  if (!item || !card) throw new Error('讲评稿中找不到对应小问，请先核对讲评范围。')
  const plan = structuredClone(draft.plan)
  const scheduled = plan.cards[card.id]
  const target = scheduled?.items[item.id]
  if (!scheduled || !target) throw new Error('讲评稿缺少这道题，请重新读取。')
  const stepIds = [attempt.step, ...attempt.origins].filter(Boolean)
  const steps = item.parts.flatMap(part => part.steps.map(step => ({ part, step })))
  const matches = steps.filter(({ step }) => step.id === attempt.step)
  const candidates = matches.length ? matches : steps.filter(({ step }) =>
    stepIds.includes(step.id) || step.evidence_point_ids.some(id => attempt.points.includes(id)))
  const linked = candidates.length === 1 ? candidates[0] : undefined
  const parts = linked ? [linked.part] : item.parts
  const canSample = sampleKey && item.lesson_samples?.wrong.some(s => s.key === sampleKey)
  const before = JSON.stringify(scheduled)
  if (target.teaching) {
    const settings = target.teaching
    settings.included = true
    if (sampleKey && canSample && item.studio?.samples.some(s => s.id === sampleKey)) {
      settings.plugins.paper = true
      if (!settings.sampleIds.includes(sampleKey)) {
        if (settings.sampleIds.length >= 2) throw new Error('本题已选 2 份原卷，请先在课堂讲评移除一份再试。')
        settings.sampleIds.unshift(sampleKey)
      }
    }
  }
  scheduled.arranged = true
  if (scheduled.tier === '不讲' || canSample) scheduled.tier = '精讲'
  for (const part of parts) target.parts[part.key] = true
  if (sampleKey && canSample && !target.samples.wrong.includes(sampleKey)) {
    if (target.samples.wrong.length >= 3) throw new Error('本题已选 3 份错卷，请先在课堂讲评移除一份再试。')
    target.samples.wrong.push(sampleKey)
  }
  if (sampleKey && linked && item.crop_pool.some(s => s.key === sampleKey)) {
    const existing = target.added.find(a => a.step === linked.step.id && a.key === sampleKey)
    if (existing) existing.included = true
    else target.added.push({
      id: 'cause-' + crypto.randomUUID(), step: linked.step.id, key: sampleKey,
      title: attempt.kind || '典型失分作答', included: true, focus: null,
    })
  }
  return { plan, revision: draft.revision, changed: before !== JSON.stringify(scheduled),
    notice: canSample ? '已加入讲评' : '已加入讲评（仅题目）' }
}

export async function addCauseToLesson(selection: Selection, item: Attempt, sampleKey?: string) {
  const { session, className } = selection
  if (session !== item.exam || item.state !== 'independent') throw new Error('请选择本场失分作答。')
  let state = await reviewLessonsApi.get(session, className)
  if (!state.draft) state = await reviewLessonsApi.create(session, className)
  const { plan, revision, changed, notice } = includeCause(state, selection, item, sampleKey)
  if (changed) {
    const saved = await reviewLessonsApi.save(session, className, revision, plan)
    if (!saved.draft || saved.draft.session_id !== session || saved.draft.class_name !== className
        || saved.draft.revision <= revision) throw new Error('未确认讲评保存结果，请重试。')
  }
  return notice
}
