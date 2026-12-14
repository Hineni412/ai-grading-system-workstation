import type {
  ChapterExamCellColumn as Tier,
  ChapterExamChapter as Chapter,
  ChapterExamSection as Section,
  ChapterExamSkillRow as Skill,
  ChapterExamStage as Stage,
} from '../../api/question-bank'
import type { TrainingOverviewNode } from '../../api/training'
import { isWeakAndFrequent, weakShareOf } from './chapterExamWeak'

export const stages = ['midterm', 'final'] as const
export const stageNames = { midterm: '期中', final: '期末' }
export const tiers = ['basic', 'mid', 'hard'] as const
export const tierNames = { basic: '基础', mid: '中档', hard: '提高' }
export const positions = Array.from({ length: 20 }, (_, i) => i === 19 ? '20+' : String(i + 1))
export type ChapterView = 'home' | 'atlas' | 'lesson'
export interface ExamEvidence {
  nodes: ReadonlyMap<string, TrainingOverviewNode>
  state: 'loading' | 'error' | 'ready'
}
export interface ExamSubset {
  section: Section
  skill?: Skill
  stage?: Stage
  tier?: Tier
  position?: string
}

export function chapterName(chapter: Chapter) {
  return chapter.label.replace(/^第\S+章\s*/, '')
}
export function sectionNumber(section: Section) {
  return section.label.match(/^\d+(?:\.\d+)+|^[☆★*]/)?.[0] || (section.synthesis ? '综合' : '选学')
}
export function sectionName(section: Section) {
  return section.label.replace(/^(?:\d+(?:\.\d+)+|[☆★*]|选学)\s*/, '')
}
export function chapterTotal(chapter: Chapter) {
  return chapter.totals.midterm.main + chapter.totals.final.main
}
export function coverageCount(section: Section) {
  return section.coverage.midterm.groups + section.coverage.final.groups
}
export function mainSection(chapter: Chapter) {
  return [...chapter.sections].sort((a, b) =>
    coverageCount(b) - coverageCount(a) || b.main_count - a.main_count)[0]
}
export function difference(section: Section) {
  const { midterm, final } = section.coverage
  return midterm.percent === null || final.percent === null ? null : final.percent - midterm.percent
}
export function signed(n: number | null) {
  return n === null ? '—' : n > 0 ? '+' + n : String(n)
}
export function percent(n: number | null) {
  return n === null ? '—' : n + '%'
}
export function coverageHint(section: Section) {
  return stages.map(stage => {
    const c = section.coverage[stage]
    return `${stageNames[stage]} ${c.groups}/${c.of} 组 · ${percent(c.percent)} · ${c.questions} 题`
  }).join('\n')
}

export function evidenceFor(row: Skill, evidence: ExamEvidence) {
  return row.key && evidence.state === 'ready' ? evidence.nodes.get(row.key) : undefined
}
export function priority(row: Skill, evidence: ExamEvidence) {
  return isWeakAndFrequent(row.total, evidenceFor(row, evidence))
}
export function priorityCount(section: Section, evidence: ExamEvidence): number | null {
  if (!section.skills.some(row => weakShareOf(evidenceFor(row, evidence)).denominator > 0)) return null
  return section.skills.filter(row => priority(row, evidence)).length
}

export function skillIds(skill: Skill, stage: Stage): number[] {
  return skill.stage_question_ids?.[stage] ?? [...new Set([
    ...tiers.flatMap(tier => skill.cells[stage][tier]),
    ...Object.values(skill.positions[stage]).flat(),
  ])]
}
export function subsetIds({ section, skill, stage, tier, position }: ExamSubset) {
  const ids = new Set<number>()
  for (const row of skill ? [skill] : section.skills) {
    for (const key of stage ? [stage] : stages) {
      const matches = tier ? row.cells[key][tier] : skillIds(row, key)
      const atPosition = position ? new Set(row.positions[key][position]) : null
      for (const id of matches) if (!atPosition || atPosition.has(id)) ids.add(id)
    }
  }
  return [...ids]
}

interface GroupRow {
  key: string
  section: Section
  sections: Section[]
  row: Skill
  total: number
  groups: number | null
}
export function chapterPriorities(chapter: Chapter, evidence: ExamEvidence) {
  const merged = new Map<string, GroupRow>()
  for (const section of chapter.sections) {
    for (const row of section.skills) {
      const key = row.key ?? 'unlinked:' + section.id
      const entry = merged.get(key)
      if (!entry) {
        merged.set(key, { key, row, section, sections: [section], total: row.total,
          groups: row.unlinked ? null : row.chapter_group_count ?? row.group_count })
        continue
      }
      entry.sections.push(section)
      entry.total += row.total
      // 各节的卷组可能重叠。旧版数据没有章内并集时，不用相加的组数冒充去重值。
      entry.groups = row.chapter_group_count ?? null
      if (row.group_count > entry.row.group_count) Object.assign(entry, { row, section })
    }
  }
  return Array.from(merged.values(), entry => {
    const node = evidenceFor(entry.row, evidence)
    return { ...entry, ...weakShareOf(node), flagged: isWeakAndFrequent(entry.total, node) }
  })
}
