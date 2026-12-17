import type { ConfigEditorRow } from '../../../api/config-workspace'
import type { ScoreNote, ScoreSuggestion, SuggestionPatch } from '../../../api/score-suggestions'

export type Row = ConfigEditorRow & { justification?: string; answer_anchor?: string }
export interface Target {
  id: string
  label: string
  objective: boolean
  group: boolean
  parent?: Target
  rows: Row[]
}
export interface Note { id: string; no: number; text: string; target: Target }
export interface Proposal extends Note {
  before: Row[]; after: Row[]; structural: boolean; kind: string
  old: number; now: number; message: string; conflict: boolean; manual: boolean; matched: boolean
}

export function targets(rows: Row[]) {
  const map = new Map<string, Target>()
  for (const r of rows) {
    const objective = ['choice','fill_blank','multi_choice'].includes(r.question_type)
    const key = 'group:' + (objective ? r.question_type : r.question_id + ':' + r.part_id)
    const suffix = r.part_label === '整题' || r.part_label === r.question_id ? '' : r.part_label
    const label = objective ? (r.question_type === 'fill_blank' ? '填空题' : '选择题') : r.question_id + suffix
    if (!map.has(key)) map.set(key, { id: key, label, objective, group: true, rows: [] })
    const parent = map.get(key)!
    parent.rows.push(r)
    map.set(r.row_id, { id: r.row_id, label: objective ? r.question_id + suffix : label + ' · ' + r.step_id,
      rows: [r], parent, group: false, objective })
  }
  return map
}

export function titleFor(t: Target) {
  if (t.group) return (t.objective ? '整组 · ' : '整问 · ') + t.rows.length + ' 个评分点'
  return t.objective ? t.rows[0]!.standard_answer : t.rows[0]!.core_goal
}
export function startText(t: Target) {
  if (t.group) return t.objective ? '例如，每题改成 4 分' : '例如，前两步合并，保留判定要求'
  return t.objective ? '例如，这题改成 4 分' : '例如，拆成两个评分点，分别给 2 分和 1 分'
}
export const sum = (rows: Row[]) => +rows.reduce((total,r) => total + (r.score ?? 0), 0).toFixed(6)
export const same = (a: unknown,b: unknown) => JSON.stringify(a) === JSON.stringify(b)
export const delta = (n: number) => (n > 0 ? '+' : '−') + Math.abs(n)

export function prepare(notes: Note[], protectedIds: Set<string>) {
  const used = new Set<string>()
  const packets: { note: Note; rows: Row[]; request: ScoreNote }[] = []
  const direct = new Set(notes.filter(n => !n.target.group).map(n => n.id))
  let error = ''
  for (const note of notes) {
    const { target: t, text } = note
    const part = t.parent ?? t
    let rows = t.rows
    const merge = /合并|合成|合为|并成/.test(text)
    const split = /拆|细分|分成/.test(text)
    if ((merge || split) && !t.objective) {
      let start = t.group ? 0 : part.rows.indexOf(t.rows[0]!)
      if (t.group) {
        const match = text.normalize('NFKC').match(/(?:第|S)\s*(\d+|[一二三四五六七八九])/i)?.[1]
        if (match) start = (Number(match) || '零一二三四五六七八九'.indexOf(match)) - 1
        else if (split && part.rows.length > 1) error = '请在需要拆分的具体步骤上写批注。'
      } else if (merge && /上一步|前一步/.test(text)) start--
      const count = merge ? (t.group && /全部|所有/.test(text) ? part.rows.length : 2) : 1
      if (start < 0 || start + count > part.rows.length) error = '请选中同一小问内有效的相邻步骤。'
      rows = part.rows.slice(start, start + count)
    }
    const selected = rows.filter(r => r.row_id === t.id || (!protectedIds.has(r.row_id) && !(t.group && direct.has(r.row_id))))
    if (!selected.length || (rows.length !== selected.length && (merge || split || /分别|依次/.test(text)))) {
      error = '批注涉及已手改或已单独批注的项。请直接在对应题目或步骤上写修改意见。'
    }
    if (selected.some(r => used.has(r.row_id))) error = '有两条批注改动同一步骤，请合并意见后再发送。'
    selected.forEach(r => used.add(r.row_id))
    packets.push({ note, rows: selected, request: {
      text, row_ids: selected.map(r => r.row_id), anchor: t.group ? null : t.id,
    } })
  }
  if (packets.length > 60 || used.size > 200) error = '一次最多发送 60 条批注、200 个评分点。请分批处理。'
  return { packets, error }
}
export type Packet = ReturnType<typeof prepare>['packets'][number]

function patchRow(row: Row, patch: SuggestionPatch, extra: boolean): Row {
  if (!extra) return { ...row, ...patch }
  return { ...row, ...patch, manual_score: false, evidence: null, standard_answer: '', accepted_answers: [],
    require_final_answer: null, answer_only_max_score: null, equation_policy: null, final_answer_rule: '',
    part_deduction_rules: [], match_rule: '' }
}
export function resolveSuggestion(packet: Packet, result: ScoreSuggestion, latest: Map<string,Row>,
  manualIds: Set<string>): Proposal {
  const structural = 'operation' in result && result.operation !== 'edit'
  const blocked = packet.rows.some(r => manualIds.has(r.row_id) && r.row_id !== packet.note.id)
  const scoped = packet.rows.filter(r => !blocked || structural || !manualIds.has(r.row_id))
  const before = (scoped.length ? scoped : packet.rows).map(original => {
    const row = latest.get(original.row_id) ?? original
    if (!structural || !row.evidence?.points.length) return row
    return { ...row,
      justification: row.evidence.points.map(point => point.justification).join('；'),
      answer_anchor: row.evidence.points.map(point => point.answer_anchor).join('；'),
    }
  })
  const manual = before.some(r => manualIds.has(r.row_id))
  let message = 'message' in result ? result.message : ''
  if (blocked && (!scoped.length || structural)) message = '涉及新的手动改分，已保留。请在对应步骤重新批注。'
  let after = before
  if ('patches' in result && !message) {
    after = structural ? result.patches.map((p, i) => patchRow(before[0]!, p, i > 0))
      : before.map(r => patchRow(r, result.patches[packet.rows.findIndex(v => v.row_id === r.row_id)]!, false))
  }
  const conflict = !message && before.some((r,i) => (manualIds.has(r.row_id)
    || r.score !== packet.rows.find(v => v.row_id === r.row_id)?.score) && (structural || r.score !== after[i]?.score))
  const score = before.some((r,i) => r.score !== after[i]?.score)
  const other = displayFields.some(([key]) => key !== 'score' && before.some((r,i) => !same(r[key],after[i]?.[key])))
  const matched = !message && !score && !other && !structural
  const kind = structural ? (before.length > 1 ? '合并' : '拆分') : score ? (other ? '分值与规则' : '分值') : '规则'
  return { ...packet.note, before, after, message, manual, matched, structural, kind, old: sum(before),
    now: sum(after), conflict }
}

export function assemble(rows: Row[], groups: Proposal[]) {
  const next = [...rows]
  for (const g of groups) {
    if (g.structural) {
      const index = next.findIndex(r => r.row_id === g.before[0]!.row_id)
      next.splice(index, g.before.length, ...g.after)
    } else for (const r of g.after) {
      const index = next.findIndex(v => v.row_id === r.row_id)
      if (index >= 0) next[index] = r
    }
  }
  return next
}

export const displayFields = [
  ['score','分值'],['core_goal','评分点'],['required_elements','达成规则'],['standard_answer','参考解答'],
  ['accepted_answers','等价答案'],['equivalent_rules','等价作答'],['deduction_rules','不算达成'],
  ['part_deduction_rules','小问扣分规则'],['final_answer_rule','写答要求'],['answer_only_max_score','仅写答案最高分'],
  ['require_final_answer','要求最终答案'],['allow_alternative_methods','允许其他解法'],['match_rule','判定规则'],
  ['answer_anchor','判定结论'],['justification','判定依据'],
] as const
export type Field = typeof displayFields[number][0]
export const chunks = (v: unknown): unknown[] => Array.isArray(v) ? v : [v]
export const has = (v: unknown) => Array.isArray(v) ? v.length > 0 : v != null && v !== ''
export function format(v: unknown, key: Field) {
  if (typeof v === 'boolean') return v ? '是' : '否'
  if (key === 'score' || key === 'answer_only_max_score') return v + ' 分'
  return String(v ?? '')
}
export function summary(g: Proposal) {
  if (g.matched) return '已与当前一致'
  if (g.structural) return g.before.map(r => r.score).join(' + ') + ' → ' + g.after.map(r => r.score).join(' + ') + ' 分'
  if (g.kind !== '规则') return (g.target.group ? g.before.length + ' 项合计 ' : '') + g.old + ' → ' + g.now + ' 分'
  return '调整' + (displayFields.find(([k]) => !same(g.before[0]?.[k],g.after[0]?.[k]))?.[1] ?? '规则')
}
