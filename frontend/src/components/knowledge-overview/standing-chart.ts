import type { TrainingOverviewExamPosition } from '../../api/training'

export interface StandingChartPoint {
  sessionId: number
  name: string
  position: TrainingOverviewExamPosition | null
}

function esc(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function pointTitle(point: StandingChartPoint): string {
  const p = point.position
  if (!p || p.status === 'missing') return `${point.name} · 无成绩`
  if (p.status === 'absent') return `${point.name} · 缺考`
  const details = [point.name]
  if (p.score != null) details.push(`${p.score} 分`)
  if (p.rank != null && p.participant_count != null) details.push(`第 ${p.rank}/${p.participant_count} 名`)
  if (p.percentile != null) details.push(`超过 ${Math.round(p.percentile * 100)}%`)
  return details.join(' · ')
}

export function standingSparkline(points: StandingChartPoint[]): string {
  const w = 30 * points.length + 6
  const h = 32
  const pad = 6
  const x = (i: number) => 3 + 15 + 30 * i
  const y = (p: number) => pad + (1 - p) * (h - pad * 2)
  let segs = ''
  let marks = ''
  let prev = -1
  points.forEach((point, i) => {
    const p = point.position
    if (!p || p.status === 'missing') { prev = -1; return }
    if (p.status === 'absent') {
      marks += `<g><title>${esc(pointTitle(point))}</title>`
        + `<circle cx="${x(i)}" cy="${pad + 3}" r="4" fill="var(--color-bg-surface)" stroke="var(--color-danger)" stroke-width="1.6"/>`
        + `<text x="${x(i)}" y="${h - 2}" font-size="var(--font-size-caption)" fill="var(--color-danger)" text-anchor="middle">缺</text></g>`
      prev = -1
      return
    }
    const pct = p.percentile
    if (pct == null) { prev = -1; return }
    if (prev >= 0) {
      const before = points[prev]?.position
      if (before?.percentile != null) {
        segs += `<line x1="${x(prev)}" y1="${y(before.percentile)}" x2="${x(i)}" y2="${y(pct)}" stroke="var(--color-accent)" stroke-width="1.4"/>`
      }
    }
    marks += `<g><title>${esc(pointTitle(point))}</title><circle cx="${x(i)}" cy="${y(pct)}" r="3.2" fill="var(--color-accent)"/></g>`
    prev = i
  })
  return `<svg class="standing-spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">${segs}${marks}</svg>`
}

export function standingDetailChart(points: StandingChartPoint[], selectedSessionId: number): string {
  if (!points.length) return ''
  const width = 600
  const height = 112
  const pad = 6
  const cell = width / points.length
  const x = (i: number) => (i + 0.5) * cell
  const y = (percentile: number) => pad + (1 - percentile) * (height - pad * 2)
  const selected = points.findIndex(point => point.sessionId === selectedSessionId)
  const grid = [0, 0.5, 1].map(value =>
    `<line x1="0" x2="${width}" y1="${y(value)}" y2="${y(value)}" stroke="var(--color-border-default)"${value === 0.5 ? ' stroke-dasharray="4 4"' : ''}/>`).join('')
  const highlight = selected < 0 ? '' :
    `<rect x="${selected * cell}" y="${pad}" width="${cell}" height="${height - pad * 2}" fill="var(--color-accent-subtle)"/>`
  let segments = ''
  let marks = ''
  let previous: { x: number; y: number } | null = null
  points.forEach((point, i) => {
    const p = point.position
    if (p?.status !== 'taken' || p.percentile == null) { previous = null; return }
    const current = { x: x(i), y: y(p.percentile) }
    if (previous) {
      segments += `<line x1="${previous.x}" y1="${previous.y}" x2="${current.x}" y2="${current.y}" vector-effect="non-scaling-stroke"/>`
    }
    if (selected === i) marks += `<circle cx="${current.x}" cy="${current.y}" r="8" fill="var(--color-bg-surface)" stroke="var(--color-accent)"/>`
    marks += `<circle cx="${current.x}" cy="${current.y}" r="5" fill="var(--color-accent)"><title>${esc(pointTitle(point))}</title></circle>`
    previous = current
  })
  return `<svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">${highlight}${grid}<g stroke="var(--color-accent)" stroke-width="2">${segments}</g>${marks}</svg>`
}
