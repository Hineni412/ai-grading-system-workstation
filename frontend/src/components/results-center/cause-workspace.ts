import { ref, shallowRef, watch } from 'vue'
import type { Attempt, CauseRow, Cohort, Lens, Overview, Slot } from '../../api/cause-analysis'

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
export const textQuery = (s: string) => s.replaceAll('（', '(').replaceAll('）', ')').replaceAll(/\s/g, '').toLowerCase()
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
export const displayName = (row: CauseRow) => compactNames[row.key] || row.name
export function unavailable(row: CauseRow, group: Cohort) {
  return !row.counts.observed || (['again', 'better', 'both'].includes(group) && !row.comparable)
}
export function scopeLabel(data: Overview, axis: Lens) {
  const past = data.coverage.slice(1)
  if (!past.length) return '暂无可比考试'
  const evidence = (c: Record<string, number>) => axis === 'skill' ? c.lost || c.done : c.known
  const valid = past.filter(evidence).length
  const scoreOnly = past.filter(c => c.items && c.import_only === c.items).length
  const name = axis === 'skill' ? '步骤' : '机制'
  const hint = !evidence(data.coverage[0]!) ? '本场无' + name + '证据'
    : !data[axis].some(row => row.comparable) ? '暂无可比记录' : ''
  return [hint, '此前 ' + past.length + ' 场中 ' + valid + ' 场有' + name + '证据',
    scoreOnly ? scoreOnly + ' 场仅导入成绩' : ''].filter(Boolean).join(' · ')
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
  id: string; title: string; skill: string; name: string; kind: string; pattern: string; events: Attempt[]
}
export function casesOf(rows: Attempt[]) {
  const result = new Map<string, Case>()
  for (const row of rows) {
    if (!row.case_id) continue
    if (!result.has(row.case_id)) result.set(row.case_id, {
      id: row.case_id, title: row.label || row.kind, name: row.name, skill: row.skill,
      kind: row.kind, pattern: row.pattern, events: [],
    })
    const group = result.get(row.case_id)!
    group.events.push(row)
    // A mixed group belongs to the mechanism list. A skill drill-down
    // contains only the independent losses, so its agenda selection differs.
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
  const first = hits.find(e => e.exam === exam)
  if (!first) return []
  const others = hits.filter(e => across ? e.exam !== exam : e.exam === exam && e.q !== first.q)
  const second = others.find(e => e.exam === others[0]?.exam && (e.skill !== first.skill || e.kind !== first.kind)) ?? others[0]
  return second ? [first, second] : [first]
}

export interface Choice { item: Case; selected: string[] }
export interface CauseWorkspace {
  pastOpen?: boolean
  axis: 'skill' | 'kind'; key: string
  session: number; revision?: number; limit: number; expanded: boolean; question: string; drill: string
  picks: Record<string, Choice[]>; versions: Map<string, string>
}
export function coverage(picks: Choice[]) {
  const seen = new Set<number>()
  return picks.map(pick => {
    const rows = pick.item.events.filter(e => pick.selected.includes(e.q))
    const ids = people(rows)
    const shared = ids.find(uid => pick.selected.every(q => rows.some(e => e.q === q && e.uid === uid)))
    const examples = pick.selected.map(q => rows.find(e => e.q === q && (!shared || e.uid === shared))!)
    const before = seen.size
    ids.forEach(uid => seen.add(uid))
    return { ...pick, total: seen.size, extra: seen.size - before, ids, shared, examples }
  })
}
