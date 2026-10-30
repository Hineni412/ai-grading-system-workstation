import type { TrainingOverviewExamPosition } from '../../api/training'

export interface StandingChartPoint {
  sessionId: number
  name: string
  position: TrainingOverviewExamPosition | null
}

const BANDS: Array<[number, number, string]> = [
  [0.8, 1.0, 'var(--color-success-subtle)'],
  [0.5, 0.8, 'var(--color-info-subtle)'],
  [0.2, 0.5, 'var(--color-warning-subtle)'],
  [0.0, 0.2, 'var(--color-danger-subtle)'],
]

function esc(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function pointTitle(point: StandingChartPoint): string {
  const p = point.position
  if (!p || p.status === 'missing') return `${point.name} · 无成绩`
  if (p.status === 'absent') return `${point.name} · 缺考`
  return `${point.name} · ${p.score} 分 · 第 ${p.rank}/${p.participant_count} 名 · 超过 ${Math.round((p.percentile ?? 0) * 100)}%`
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
    const pct = p.percentile ?? 0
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

export function standingDetailChart(points: StandingChartPoint[]): string {
  const w = 560
  const h = 150
  const pl = 30
  const pr = 14
  const pt = 12
  const pb = 26
  const iw = w - pl - pr
  const ih = h - pt - pb
  const x = (i: number) => pl + (points.length <= 1 ? iw / 2 : (iw * i) / (points.length - 1))
  const y = (p: number) => pt + (1 - p) * ih
  let out = BANDS.map(([lo, hi, c]) =>
    `<rect x="${pl}" y="${y(hi)}" width="${iw}" height="${(y(lo) - y(hi)).toFixed(1)}" fill="${c}"/>`).join('')
  out += [0.2, 0.5, 0.8].map(p =>
    `<line x1="${pl}" x2="${pl + iw}" y1="${y(p)}" y2="${y(p)}" stroke="var(--color-border-default)" stroke-width="0.6"/>`).join('')
  out += [0, 0.5, 1].map(p =>
    `<text x="${pl - 4}" y="${y(p) + 3}" font-size="8" fill="var(--color-text-muted)" text-anchor="end">${Math.round(p * 100)}%</text>`).join('')
  let marks = ''
  let prev = -1
  points.forEach((point, i) => {
    const p = point.position
    const name = esc(point.name)
    marks += `<text x="${x(i)}" y="${h - 8}" font-size="10" fill="var(--color-text-secondary)" text-anchor="middle">${name}</text>`
    if (!p || p.status === 'missing') { prev = -1; return }
    if (p.status === 'absent') {
      marks += `<g><title>${esc(pointTitle(point))}</title>`
        + `<text x="${x(i)}" y="${y(0) + 4}" font-size="10" fill="var(--color-danger)" text-anchor="middle">缺考</text></g>`
      prev = -1
      return
    }
    const pct = p.percentile ?? 0
    if (prev >= 0) {
      const before = points[prev]?.position
      if (before?.percentile != null) {
        marks += `<line x1="${x(prev)}" y1="${y(before.percentile)}" x2="${x(i)}" y2="${y(pct)}" stroke="var(--color-accent)" stroke-width="1.6"/>`
      }
    }
    marks += `<g><title>${esc(pointTitle(point))}</title>`
      + `<circle cx="${x(i)}" cy="${y(pct)}" r="4" fill="var(--color-accent)"/>`
      + `<text x="${x(i)}" y="${y(pct) - 8}" font-size="10" fill="var(--color-text-primary)" text-anchor="middle">${p.score ?? ''}</text></g>`
    prev = i
  })
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img">${out}${marks}</svg>`
}
