import type { LossSource, StepTrace, TraceNode } from '../../api/step-diagnosis'
import type { StepMastery, TrainingKeyStepTypeStatsResponse, TrainingOverviewStudent } from '../../api/training'

export type StepMember = { student: TrainingOverviewStudent; item: StepMastery }
export const stepStatus = {
  repeated: '跨场反复', multiple: '同场多处', single: '单场一次',
  improved: '近期改善', observed: '单场完成', consistent: '多场完成',
} satisfies Record<StepMastery['status'], string>

export const rate = (node: Pick<TraceNode, 'observed' | 'independent'>) =>
  node.observed ? Math.round(100 * node.independent / node.observed) : 0

export interface CauseBranch {
  id: string
  name: string
  mechanism: string
  foundation: boolean
  count: number
  repeated: boolean
}

export function traceBranches(trace: StepTrace, root: string, personal = false, include?: (s: LossSource) => boolean) {
  const grouped = new Map<string, LossSource[]>()
  for (const source of trace.nodes[root]?.causes ?? []) {
    const node = trace.nodes[source.key]
    if (!node?.independent || (include && !include(source))) continue
    const ids = grouped.get(source.key) ?? []
    ids.push(source)
    grouped.set(source.key, ids)
  }
  return [...grouped].map(([id, sources]) => {
    const node = trace.nodes[id]!
    const mechanisms = new Set(sources.map(s => s.mechanism).filter(Boolean))
    return {
      id, name: node.name, foundation: id !== root && node.volume > 0 && node.volume < (trace.nodes[root]?.volume || 0),
      mechanism: [...mechanisms].join('、'), repeated: sources.some(s => s.repeated),
      count: new Set(sources.map(s => personal ? `${s.session_id}:${s.question_id}` : s.student_id)).size,
      sources,
    }
  }).sort((a, b) => b.count - a.count)
}

export function seventhBadge(trace: StepTrace, root: string) {
  const entry = traceBranches(trace, root).find(b => b.foundation && trace.nodes[b.id]!.volume <= 2)
  if (entry) return { tone: 'hot', label: trace.nodes[entry.id]!.volume === 1 ? '七上基础' : '七下基础' }
}

export function typeBranches(stats: TrainingKeyStepTypeStatsResponse, type: string) {
  const nodes = new Map<string, { name: string; students: Set<string>; prior?: string; foundation: boolean; kinds: Set<string> }>()
  function add(id: string, name: string, student: string, foundation: boolean, source?: LossSource) {
    let item = nodes.get(id)
    if (!item) {
      item = { name, students: new Set(), foundation, kinds: new Set() }
      nodes.set(id, item)
    }
    item.students.add(student)
    if (source?.mechanism) item.kinds.add(source.mechanism)
    if (source?.repeated) item.prior = student
    if (foundation) item.foundation = true
  }
  const trace = stats.trace
  for (const [student, items] of Object.entries(stats.step_mastery ?? {})) {
    for (const step of items) {
      const node = trace?.nodes[step.key]
      for (const event of step.events) {
        if (!event.lost || !event.type_keys.includes(type)) continue
        const matched = node?.causes?.filter(s => s.student_id === student && s.session_id === event.session_id
          && s.question_id === event.question_id) ?? []
        if (!matched.length) add(step.key, step.name, student, false)
        for (const s of matched) {
          const action = trace?.nodes[s.key]
          if (action?.independent) add(s.key, action.name, student, action.volume > 0 && action.volume < step.volume, s)
        }
      }
    }
  }
  // 旧快照可能只有按题型汇总的独立失分名单，不采用旧图中的共现边。
  if (!nodes.size) {
    for (const entry of stats.chains[type]?.nodes ?? []) {
      if (entry.failed) for (const student of entry.students) add(entry.key, entry.name, student, entry.earlier)
    }
  }
  return [...nodes].map(([id, item]) => ({
    id, name: item.name, foundation: item.foundation, count: item.students.size,
    students: [...item.students], prior: item.prior, repeated: !!item.prior, mechanism: [...item.kinds].join('、'),
  })).sort((a, b) => b.count - a.count)
}
