import type { StepTrace, TraceNode, TraceTone } from '../../api/step-diagnosis'
import type { StepMastery, TrainingOverviewStudent } from '../../api/training'

export type StepMember = { student: TrainingOverviewStudent; item: StepMastery }
export const stepStatus = {
  repeated: '跨场反复', multiple: '同场多处', single: '单场一次',
  improved: '近期改善', observed: '单场完成', consistent: '多场完成',
} satisfies Record<StepMastery['status'], string>

export const toneLabel = { hot: '实测共卡', warn: '局部预警', ok: '基础过关', check: '建议排查' }
export const rate = (node: Pick<TraceNode, 'observed' | 'independent'>) =>
  node.observed ? Math.round(100 * node.independent / node.observed) : 0

export function seventhBadge(trace: StepTrace | undefined, root: string) {
  if (!trace) return
  const path = trace.paths[root] ?? {}
  for (const tone of ['hot', 'warn', 'check', 'ok'] as const) {
    const match = Object.keys(path).filter(key => key !== root && path[key]?.tone === tone)
      .map(key => trace.nodes[key]?.volume).filter(v => v === 1 || v === 2).sort()[0]
    if (match) return { tone, label: ({ hot: '实证', warn: '预警', check: '排查', ok: '过关' })[tone]
      + ' · ' + (match === 1 ? '七上' : '七下') }
  }
}

export function traceLanes(trace: StepTrace, root: string, measured: boolean, compact = false, selected = root) {
  const path = trace.paths[root] ?? {}
  const current = trace.nodes[root]?.volume ?? 0
  function lane(key: string, volume: number) {
    if (key === root) return '当前卡点'
    if (volume === current) return '本册前置'
    if (volume === 1) return '七上'
    if (volume === 2) return '七下'
    if (volume === 3 || volume === 4) return current === 4 ? '八上' : '八年级'
    return '九上'
  }
  const groups = new Map<string, TraceNode[]>()
  const visited = new Set<string>()
  function collect(key: string) {
    const node = trace.nodes[key]
    if (!node || !path[key] || visited.has(key)) return
    visited.add(key)
    node.parents.forEach(collect)
    if (measured && path[key]?.tone === 'check') return
    const title = lane(key, node.volume)
    if (!groups.has(title)) groups.set(title, [])
    groups.get(title)!.push(node)
  }
  collect(root)
  const lanes = ['七上', '七下', '八上', '八年级', '九上', '本册前置', '当前卡点']
    .flatMap(title => groups.has(title) ? [{ title, items: groups.get(title)! }] : [])
  if (!compact || lanes.every(group => group.items.length <= 2)) return lanes
  // 紧凑视图优先保留所选节点与已有实测的路径。全幅可看所有分支。
  const weights = { hot: 4, warn: 3, ok: 2, check: 1 }
  const best = new Map<string, { keys: string[]; score: number }>()
  function route(key: string): { keys: string[]; score: number } {
    if (best.has(key)) return best.get(key)!
    const node = trace.nodes[key]!
    const options = node.parents.filter(p => path[p]).map(route)
    const parent = options.sort((a, b) => b.score - a.score)[0]
    const score = (key === selected ? 1000 : 0) + weights[path[key]!.tone]
      + (parent?.score ?? 0) + (parent && trace.nodes[parent.keys[0]!]!.volume !== node.volume ? 10 : 0)
    const branch = { keys: [key, ...(parent?.keys ?? [])], score }
    best.set(key, branch)
    return branch
  }
  const visible = new Set(route(root).keys)
  for (const key of trace.nodes[root]!.parents) {
    if (path[key]?.tone !== 'hot' || visible.has(key)) continue
    const candidate = new Set([...visible, ...route(key).keys])
    if (lanes.every(group => group.items.filter(n => candidate.has(n.key)).length <= 2)) {
      route(key).keys.forEach(k => visible.add(k))
    }
  }
  return lanes.map(group => ({ ...group, items: group.items.filter(n => visible.has(n.key)) }))
    .filter(group => group.items.length)
}

export interface TraceEdge { from: string; to: string; tone: TraceTone; d: string }
export function traceEdges(board: HTMLElement, trace: StepTrace, root: string): TraceEdge[] {
  const path = trace.paths[root] ?? {}
  const rect = board.getBoundingClientRect()
  const boxes = new Map([...board.querySelectorAll<HTMLElement>('[data-trace-key]')]
    .map(el => [el.dataset.traceKey!, el.getBoundingClientRect()]))
  const edges: TraceEdge[] = []
  for (const [to, end] of boxes) {
    for (const from of trace.nodes[to]?.parents ?? []) {
      const start = boxes.get(from)
      if (!start || !path[from]) continue
      const sameLane = Math.abs(start.left - end.left) < 2
      const x = start.right - rect.left
      const y = start.top + start.height / 2 - rect.top
      const x2 = (sameLane ? end.right : end.left) - rect.left
      const y2 = end.top + end.height / 2 - rect.top
      const bend = sameLane ? x + 15 : (x + x2) / 2
      let d = `M${x} ${y} C ${bend} ${y}, ${bend} ${y2}, ${x2} ${y2}`
      // 跨栏长边沿中间卡片的间隙绕行，避免被不相关的卡片挡住。
      if (x2 - x > start.width) {
        const columns = new Map<number, DOMRect[]>()
        for (const box of boxes.values()) {
          if (box.left <= start.left || box.left >= end.left) continue
          if (!columns.has(box.left)) columns.set(box.left, [])
          columns.get(box.left)!.push(box)
        }
        d = `M${x} ${y}`
        let left = x, top = y
        for (const column of columns.values()) {
          const first = column[0]!
          const gaps = [first.top - 6, ...column.map(card => card.bottom + 6)]
          const nextY = gaps.map(gap => gap - rect.top)
            .sort((a, b) => Math.abs(a - y2) - Math.abs(b - y2))[0]!
          const nextX = first.left - rect.left
          d += ` C ${left + 16} ${top}, ${nextX - 16} ${nextY}, ${nextX} ${nextY} H ${first.right - rect.left}`
          left = first.right - rect.left
          top = nextY
        }
        d += ` C ${left + 16} ${top}, ${x2 - 16} ${y2}, ${x2} ${y2}`
      }
      edges.push({ from, to, tone: path[from].tone, d })
    }
  }
  return edges.sort((a, b) => Number(b.tone === 'check') - Number(a.tone === 'check'))
}

export function highlighted(edges: TraceEdge[], pivot: string) {
  const marked = new Set([pivot])
  for (const [source, target] of [['from', 'to'], ['to', 'from']] as const) {
    const queue = [pivot]
    for (const key of queue) {
      for (const edge of edges) {
        if (edge[source] !== key || marked.has(edge[target])) continue
        marked.add(edge[target])
        queue.push(edge[target])
      }
    }
  }
  return marked
}
