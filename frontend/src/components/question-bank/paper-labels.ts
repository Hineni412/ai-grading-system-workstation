import type { QuestionBankPaper } from '../../api/question-bank'

export type PaperLabelSource = Pick<
  QuestionBankPaper,
  'id' | 'title' | 'year' | 'province' | 'city' | 'exam_type' | 'is_entrance_exam' | 'exam_year'
>

export type PaperKindKey = 'entrance' | 'midterm' | 'final' | 'quiz' | 'mock' | 'other'

export const PAPER_KIND_FILTERS: readonly { key: PaperKindKey; label: string }[] = [
  { key: 'entrance', label: '中考' },
  { key: 'midterm', label: '期中' },
  { key: 'final', label: '期末' },
  { key: 'quiz', label: '小测' },
]

export function paperExamYear(paper: PaperLabelSource): string | null {
  return paper.is_entrance_exam ? paper.exam_year?.year?.toString() ?? null : paper.year
}

export function paperKind(paper: PaperLabelSource): { key: PaperKindKey; label: string } | null {
  const examType = paper.exam_type?.trim() ?? ''
  const title = paper.title ?? ''
  // exam_type 先看期中/期末：后端的 is_entrance_exam 只是“中考”子串匹配，
  // “期中考试”之类会被误判为中考。
  if (examType.includes('期中')) return { key: 'midterm', label: '期中' }
  if (examType.includes('期末')) return { key: 'final', label: '期末' }
  if (paper.is_entrance_exam) return { key: 'entrance', label: '中考' }
  if (/练习|小测|测验|周测|单元|作业|小考|阶段|随堂/.test(examType)) return { key: 'quiz', label: '小测' }
  if (/模拟|一模|二模|三模|适应性/.test(examType) || /模拟|一模|二模|三模|适应性/.test(title)) {
    return { key: 'mock', label: '模拟' }
  }
  if (examType) return { key: 'other', label: examType }
  return null
}

export function paperFullTitle(paper: PaperLabelSource): string {
  return paper.title?.trim() || `未命名试卷 #${paper.id}`
}

function stripLeadingPlace(text: string, place: string): string {
  return place && text.startsWith(place) ? text.slice(place.length) : text
}

export function paperShortName(paper: PaperLabelSource): string {
  const province = paper.province?.trim() ?? ''
  const city = paper.city?.trim() ?? ''
  let name = (paper.title ?? '')
    .replace(/^\s*20\d{2}\s*[-—~至]\s*20\d{2}\s*学年(?:度)?(?:第[一二]学期)?/, '')
    .replace(/^\s*20\d{2}\s*年(?:度)?/, '')
  // 只剥除与字段值完全相同的完整省名、市名，避免把“深圳实验学校”剥成“实验学校”。
  name = stripLeadingPlace(name, province)
  name = stripLeadingPlace(name, city)
  name = name
    .replace(/[七八九]年级\s*[（(]?\s*[上下]?\s*(?:学期|册)?\s*[)）]?/g, '')
    .replace(
      /(中考|期中|期末)(?:考试|测试|检测|质量检测|调研)?/g,
      (_, keyword: string) => keyword === '中考' ? '' : keyword,
    )
    .replace(/数学/g, '')
    .replace(/试卷|试题/g, '')
    .trim()
    .replace(/^[-—·_\s]+|[-—·_\s]+$/g, '')
  if (paper.is_entrance_exam) {
    const provincePart = province.replace(/(壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区|省|市)$/, '')
    const cityPart = city.replace(/(市|地区|自治州|盟)$/, '')
    const parts = [provincePart, cityPart].filter(
      (part, index, list) => part && list.indexOf(part) === index,
    )
    const region = parts.join('·')
    const alreadyNamed = (provincePart !== '' && name.includes(provincePart))
      || (cityPart !== '' && name.includes(cityPart))
    if (region && !alreadyNamed) name = `${region}${name}`
  }
  return name.length >= 2 ? name : paperFullTitle(paper)
}
