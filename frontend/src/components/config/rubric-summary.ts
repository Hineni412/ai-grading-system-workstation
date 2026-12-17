import type { ConfigEditorRow } from '../../api/config-workspace'

const objectiveDefaults = new Set([
  '仅按标准答案或等价答案判分，不要求书写过程。',
  '选项完整且正确',
  '结果正确或与标准答案等价',
])

function choiceRestatement(text: string, answer: string): boolean {
  if (/^选[择出]正确的?(?:选项|答案)$/.test(text)) return true
  const match = text.normalize('NFKC').replace(/\s/g, '')
    .match(/^(?:作答为?|答案为?)?(?:仅|只)?(?:选择?|选出)?(?:选项)?([A-F])[。.]?$/)
  return match?.[1] === answer
}

function otherOptions(text: string, answer: string): boolean {
  const match = text.normalize('NFKC').replace(/\s/g, '')
    .match(/^(?:不接受|作答为|选择?|选项)?([A-F](?:[,、或][A-F])*)[。.]?$/)
  return Boolean(match && !match[1]!.includes(answer))
}

function numericRestatement(text: string, answer: string): boolean {
  const match = text.match(/^与(-?\d+(?:\.\d+)?)(?:数值)?相等的(?:数值)?写法均可(?:接受)?(?:，不要求书写过程)?。?$/)
  return match?.[1] === answer
}

// 仅用于浏览。逐项比对，避免把与普通选项并列的特殊判分要求一起隐藏。
export function rubricSummary(row: ConfigEditorRow, objective: boolean, single: boolean, accepted: string[]) {
  const fixed = row.answer_kind !== 'conditions'
  const standard = objective && fixed && single ? row.standard_answer.trim() : ''
  const choice = row.question_type === 'choice' && /^[A-F]$/.test(standard) && !accepted.length
  const fill = row.question_type === 'fill_blank'
  const repeatsAnswer = (text: string) => Boolean(standard) && (
    text === standard || text === '作答为' + standard || (choice && choiceRestatement(text, standard))
    || (fill && /^(?:填出正确结果|填写正确或等价的答案)$/.test(text))
  )
  const goal = row.core_goal.trim()
  const required = row.required_elements.filter(item => item.trim()
    && !(fixed && (item.trim() === goal || repeatsAnswer(item.trim()))))
  // 单项客观题的等价答案和该点的等价写法范围相同。多项时保留各自的作用范围。
  const mergeForms = objective && single && fixed
  const alternatives = row.equivalent_rules ?? []
  const equivalent = (mergeForms ? [...new Set([...accepted, ...alternatives])] : alternatives).filter(item => {
    const text = item.trim()
    if (!text || !fixed) return Boolean(text)
    if (repeatsAnswer(text) || text === goal) return false
    return !fill || !numericRestatement(text, standard)
  })
  return {
    goal: repeatsAnswer(goal) ? '' : goal || '未提供评分点',
    required,
    accepted: mergeForms ? [] : accepted,
    equivalent,
    excluded: choice ? row.deduction_rules.filter(item => !otherOptions(item, standard)) : row.deduction_rules,
    policy: standard ? row.part_deduction_rules.filter(item => !objectiveDefaults.has(item.trim())) : row.part_deduction_rules,
  }
}
