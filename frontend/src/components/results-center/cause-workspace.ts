import { ref, shallowRef, watch } from 'vue'
import type { Attempt, CauseRow, Cohort, Detail, Slot } from '../../api/cause-analysis'

export function useCauseRead<T>(request: () => ((signal: AbortSignal) => Promise<T>) | undefined) {
  const value = shallowRef<T>()
  const error = ref('')
  const retry = ref(0)
  const busy = ref(false)
  watch([request, retry], ([read], _, cleanup) => {
    const ctrl = new AbortController()
    cleanup(() => ctrl.abort())
    value.value = undefined
    error.value = ''
    busy.value = !!read
    if (!read) return
    read(ctrl.signal).then(data => {
      if (!ctrl.signal.aborted) value.value = data
    }).catch(reason => {
      if (!ctrl.signal.aborted) error.value = reason instanceof Error ? reason.message : '读取失败'
    }).finally(() => {
      if (!ctrl.signal.aborted) busy.value = false
    })
  }, { immediate: true, flush: 'sync' })
  return { value, error, busy, reload: () => { retry.value++ } }
}

export const volume = (n: number) => ['', '七上', '七下', '八上', '八下', '九上', '九下'][n] || ''
export const unique = <T>(items: T[]) => [...new Set(items)]
export const byQuestion = (a: string, b: string) => a.localeCompare(b, 'zh-CN', { numeric: true })
export const textQuery = (s: string) => s.replace(/（/g, '(').replace(/）/g, ')').replace(/\s/g, '').toLowerCase()
export const stateName: Record<string, string> = {
  independent: '独立失分', met: '已独立完成', uncertain: '待确认', conflict: '待核对', carried: '受前错影响',
  blank: '未作答', unknown: '缺少操作证据', absent: '无有效成绩', unseen: '无对应步骤记录',
  unverified: '已作答，操作待确认', method: '解法待核对', import_only: '仅导入成绩', no_steps: '无逐步记录',
}
export const historical = (row: CauseRow) => !row.counts.all && !row.counts.better && !row.counts.pending
const compactNames: Record<string, string> = {
  sk_bnu24_math_g8_upper_5_2_201: '代入消元',
  sk_bnu24_math_g8_upper_5_2_202: '加减消元',
  sk_bnu24_math_g8_upper_5_2_203: '回代求解',
  sk_bnu24_math_g8_upper_5_2_204: '整理二元一次方程',
  sk_bnu24_math_g8_upper_2_3_102: '提取平方因子化简根式',
}
export function readable(text?: string) {
  return (text || '').replace(/未保存本步作答文字|sk_[a-z0-9_-]+|(?:part[-_]\d+[-_])?step[-_]\d+(?:[-_]\w+)*/gi, '')
    .replace(/^[\s·，,：:、()（）【】\[\]→-]+|[\s·，,：:、()（）【】\[\]→-]+$/g, '').trim()
}
export const displayName = (row: CauseRow) => compactNames[row.key] || readable(row.name) || '关键步骤'

export function causeNote(item: Attempt) {
  const sentence = [item.note, item.pattern, item.title, item.label].map(readable)
    .flatMap(text => text.split(/[。；;\n]/)).find(text => /[\u4e00-\u9fff]/.test(text))
  if (sentence) return sentence.trim()
  if (item.state === 'met') return '本步已完成'
  const goal = readable(item.goal)
  if (/省略|漏写|未作答/.test(item.kind)) return goal ? '漏写了这一步，需' + goal : '作答中缺少这一步的过程'
  return readable(item.kind) || (goal ? '本步要求' + goal : stateName[item.state])
}

export function causeBranches(detail: Detail, session: number, events = detail.events) {
  const groups = new Map<string, Attempt[]>()
  for (const event of events) {
    if (event.exam !== session || event.state !== 'independent' || !event.skill) continue
    const key = event.cause_key || event.skill
    const group = groups.get(key) ?? []
    group.push(event)
    groups.set(key, group)
  }
  return [...groups].map(([id, hits]) => {
    const first = hits[0]!
    const base = detail.bases.find(b => b.key === id && b.ids.length)
    return {
      id, name: readable(first.cause_name || base?.name || first.name) || '本步失分',
      foundation: !!base || (!!first.performance_name && first.performance_name !== first.name),
      mechanism: unique(hits.map(e => e.kind).filter(Boolean)).join('、'),
      count: people(hits).length, repeated: hits.some(e => e.repeated), hits,
    }
  })
}
export function performanceTitle(row: CauseRow, branches: ReturnType<typeof causeBranches>) {
  const names = unique(branches.flatMap(branch => branch.hits.map(e => readable(e.performance_name || e.name))))
  return names.length === 1 && names[0] ? names[0] : displayName(row)
}

export function unavailable(row: CauseRow, group: Cohort) {
  return !row.counts.observed || (['again', 'better', 'both'].includes(group) && !row.comparable)
}
export function trend(slots: Slot[], skill: boolean) {
  const current = slots[0]
  const earlier = slots.slice(1).filter(s => !s.older && ['independent', 'met'].includes(s.status))
  const last = earlier.find(s => s.status === 'independent')
  if (!current) return ''
  if (!skill && ['absent', 'import_only', 'no_steps'].includes(current.status)) return stateName[current.status]
  if (!skill) return current.status !== 'independent' ? '本场未见同类记录' : last ? '跨场再错' : '本场有记录'
  if (current.status === 'met') return last ? '本场改善' : '本场已完成'
  if (current.status !== 'independent') return stateName[current.status]
  if (!last) return '本场失分'
  return earlier[0]?.status === 'met' && earlier[0].date > last.date ? '改善后再错' : '跨场再错'
}
export interface Case {
  id: string; title: string; skill: string; name: string; kind: string; events: Attempt[]
}
export function casesOf(rows: Attempt[]) {
  const result = new Map<string, Case>()
  for (const row of rows) {
    if (!row.case_id) continue
    if (!result.has(row.case_id)) result.set(row.case_id, {
      id: row.case_id, title: row.label || row.kind, name: row.name, skill: row.skill,
      kind: row.kind, events: [],
    })
    const group = result.get(row.case_id)!
    group.events.push(row)
    // 同组包含无步骤记录时，不提供会误导的跨维度定位。
    if (!row.skill) { group.skill = ''; group.name = '' }
  }
  for (const group of result.values()) {
    if (!group.skill && group.events.some(e => e.skill)) group.id += '-mixed'
  }
  const cross = (group: Case) => Number(group.events.some(e => e.q !== group.events[0]?.q))
  return [...result.values()].sort((a, b) => cross(b) - cross(a) || people(b.events).length - people(a.events).length)
}
export const people = (events: Attempt[]) => unique(events.map(e => e.uid))
export const questions = (events: Attempt[]) => unique(events.map(e => e.q)).sort(byQuestion)

export function compare(records: Attempt[], uid: number, exam: number, across: boolean) {
  const hits = records.filter(e => e.uid === uid && e.state === 'independent')
  const first = hits.find(e => across && e.exam === exam && e.repeated) ?? hits.find(e => e.exam === exam)
  if (!first) return []
  const others = hits.filter(e => across ? e.exam !== exam : e.exam === exam && e.q !== first.q)
  const key = first.cause_key || first.skill
  const sameAction = others.filter(e => key && (e.cause_key || e.skill) === key)
  const second = sameAction.find(e => first.kind && e.kind === first.kind)
    ?? (across ? sameAction.find(e => e.action_confirmed || e.kind) : undefined)
    ?? (across && first.repeated ? undefined : others[0])
  return second ? [first, second] : [first]
}

export interface CauseWorkspace {
  pastOpen?: boolean
  axis: 'skill' | 'kind'; key: string
  session: number; revision?: number; limit: number; expanded: boolean; question: string; drill: string
  versions: Map<string, string>
}
