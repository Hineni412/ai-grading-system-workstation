import type { ChapterExamSection, ChapterExamSkillRow, ChapterExamStage, ChapterExamTypicalPick } from '../../api/question-bank'

const EXAM_STAGES: readonly ChapterExamStage[] = ['midterm', 'final']

/* F 典型题：一型一卡。页面轮播与放大浏览共用同一份卡片次序与键。 */
export interface ChapterExamTypicalCard {
  row: ChapterExamSkillRow
  stages: ChapterExamStage[]
  rank: number
  key: string
  cardKey: string
  sectionId: string
  sectionLabel: string
}

export function examTargetName(row: ChapterExamSkillRow): string {
  return row.name.replace(/^(题型|技能)[·：:]\s*/, '')
}

export function examTargetKind(row: ChapterExamSkillRow): string {
  return row.target_kind === 'type' ? '题型' : '关键步骤'
}

export function typicalQuestionStages(row: ChapterExamSkillRow, pick: ChapterExamTypicalPick): ChapterExamStage[] {
  const stages = EXAM_STAGES.filter(stage => row.cells[stage][pick.tier].includes(pick.question_id))
  return stages.length === 1 ? stages : []
}

export function typicalCardsOf(section: ChapterExamSection): ChapterExamTypicalCard[] {
  const keyed = section.skills.filter(row => !row.unlinked)
  return keyed
    .filter(row => row.typical.length)
    .map(row => ({
      row,
      stages: EXAM_STAGES.filter(stage => Object.values(row.cells[stage]).some(ids => ids.length > 0)
        || Object.values(row.positions[stage]).some(ids => ids.length > 0)),
      rank: keyed.indexOf(row) + 1,
      key: row.key ?? 'unlinked',
      cardKey: `${section.id}::${row.key ?? 'unlinked'}`,
      sectionId: section.id,
      sectionLabel: section.label,
    }))
}
