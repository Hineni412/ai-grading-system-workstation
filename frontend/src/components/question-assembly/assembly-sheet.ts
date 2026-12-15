import { computed } from 'vue'

import type { AssemblyQuestion } from '../../api/assembly'
import { useAssemblyStore } from '../../stores/assembly'

const ANSWER_REVEAL = /故\s*(?:答案为|选)\s*[:：]/g

// 从 answer_text 提取最后一个「故答案为：X / 故选：X」片段（到 。或行尾）。
export function extractPrintedAnswer(answerText: string): string | null {
  const body = new DOMParser().parseFromString(answerText, 'text/html').body
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT)
  const texts: Array<{ node: Text; start: number; end: number }> = []
  let visible = ''
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node instanceof Text) {
      const start = visible.length
      visible += node.data
      texts.push({ node, start, end: visible.length })
    } else if (node instanceof HTMLBRElement) visible += '\n'
  }
  let last: RegExpExecArray | null = null
  for (const match of visible.matchAll(ANSWER_REVEAL)) last = match
  if (!last) return null
  const start = last.index + last[0].length
  let end = visible.length
  for (const stop of ['。', '\n']) {
    const index = visible.indexOf(stop, start)
    if (index >= 0 && index < end) end = index
  }
  if (end <= start) return null
  if (!visible.slice(start, end).trim()) return null
  for (const text of texts) {
    if (text.end <= start || text.start >= end) text.node.remove()
    else text.node.data = text.node.data.slice(Math.max(0, start - text.start), end - text.start)
  }
  for (const element of [...body.querySelectorAll('*')].reverse()) {
    if (!element.textContent?.trim()) element.remove()
  }
  return body.innerHTML.trim() || null
}

// 与 paper_docx_exporter._canonical_type_group 一致的三归并：
// 选择（含多选）/填空/解答；解答题子类是标签，不再单独成组。
export function canonicalTypeGroup(questionType: string | null | undefined): string {
  const value = (questionType ?? '').trim()
  if (['choice', 'single_choice', 'multiple_choice', 'multi_choice', '选择题', '多选题'].includes(value)) {
    return '选择题'
  }
  if (['fill_blank', 'blank', '填空题'].includes(value)) return '填空题'
  return '解答题'
}

// Mirrors word_renderer.answer_space_lines: choice/fill types get no reserved
// answer area, everything else reserves three handwriting lines.
export function answerSpaceLines(questionType: string | null): number {
  const value = String(questionType ?? '').toLowerCase()
  return /选择|填空|choice|fill/.test(value) ? 0 : 3
}

// 卷面一次最多渲染这么多题；更多内容用"加载更多"分块展开，
// 避免大题篮（上限 500 题）一次性渲染全部富文本与配图。
export const SHEET_CHUNK_SIZE = 20

export interface SheetSection {
  id: string
  title: string
  /** canonical type name when layout is grouped_by_type, else null. */
  type: string | null
  questions: AssemblyQuestion[]
}

export function useSheetSections() {
  const assembly = useAssemblyStore()
  const editableSections = computed(() => assembly.draft.sections.filter(
    (section) => section.id !== 'unassigned',
  ))
  const assignedQuestionIds = computed(() => new Set(
    editableSections.value.flatMap((section) => section.question_ids),
  ))
  const sheetSections = computed<SheetSection[]>(() => {
    if (assembly.draft.layout_mode === 'sections' && editableSections.value.length > 0) {
      const manualSections = editableSections.value.map((section) => ({
        id: section.id,
        title: section.title,
        type: null,
        questions: section.question_ids
          .map((id) => assembly.questionMap.get(id))
          .filter((item): item is AssemblyQuestion => item !== undefined),
      }))
      const remaining = assembly.orderedQuestions.filter(
        (question) => !assignedQuestionIds.value.has(question.id),
      )
      return remaining.length
        ? [...manualSections, { id: 'unassigned', title: '未分节', type: null, questions: remaining }]
        : manualSections
    }
    if (assembly.draft.layout_mode === 'grouped_by_type') {
      const groups = new Map<string, AssemblyQuestion[]>()
      for (const question of assembly.orderedQuestions) {
        const type = canonicalTypeGroup(question.question_type)
        groups.set(type, [...(groups.get(type) ?? []), question])
      }
      return ['选择题', '填空题', '解答题'].filter(title => groups.has(title)).map((title, index) => ({
        id: `type-${index}`,
        title,
        type: title,
        questions: groups.get(title) ?? [],
      }))
    }
    return [{
      id: 'all',
      title: '试题',
      type: null,
      questions: assembly.orderedQuestions,
    }]
  })
  return { editableSections, assignedQuestionIds, sheetSections }
}
