import type { Finding } from '../../api/overview-findings'
import { axes, rank } from './finding-groups'
import type { FindingsQuestion } from './overview-findings'
import { compareByRate } from './results-overview'
import type { CauseLink } from './results-navigation'

export function guideFor(facts: Finding[], questions: FindingsQuestion[]) {
  const { series, single, kinds } = axes(facts)
  const common = series ?? rank(kinds, 'repeat')[0] ?? rank(kinds, 'people')[0]
  const key = series?.rows[0]?.skill?.key
  const link: CauseLink | undefined = key ? { causeView: 'steps', step: key }
    : common ? { causeView: 'mechanisms', mechanism: common.title } : undefined
  const scored = questions.filter(q => q.rate !== null && q.structure.resolved > 0)
  const question = scored.find(q => q.questionId === single?.questions[0]) ?? scored.sort(compareByRate)[0]
  return { common, link, question, single }
}

export function suggestedQuestions<T extends { class_rate: number }>(questions: T[]) {
  return questions.filter(q => Number.isFinite(q.class_rate) && q.class_rate < .6)
}
