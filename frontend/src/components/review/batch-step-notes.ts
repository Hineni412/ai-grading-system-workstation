import { circledStep, stepNote, type StepMark } from '../results-center/step-marks'

export interface BatchStepNote {
  text: string
  tone: StepMark['tone']
  unlocated: boolean
  teacher: boolean
  marks: StepMark[]
}

// 只合并展示，分数、证据位置和教师判定仍按原步骤关联。
export function batchStepNotes(marks: StepMark[]): BatchStepNote[] {
  const groups: BatchStepNote[] = []
  for (const mark of [...marks].sort((a, b) => a.index - b.index)) {
    if (mark.tone === 'success') continue
    const text = stepNote(mark).trim()
    const group = groups.find(g => g.text === text && g.tone === mark.tone
      && g.teacher === mark.teacherOverride
      && g.marks[0]?.partId === mark.partId
      && g.marks[0]?.carriedFrom === mark.carriedFrom)
    if (group) {
      group.marks.push(mark)
      if (mark.box) group.unlocated = false
    }
    else groups.push({ text, tone: mark.tone, unlocated: !mark.box, teacher: mark.teacherOverride, marks: [mark] })
  }
  return groups.sort((a, b) => Number(b.tone === 'warning') - Number(a.tone === 'warning'))
}

export function stepRange(marks: StepMark[]): string {
  const ranges: string[] = []
  const indices = [...new Set(marks.map(mark => mark.index))]
  for (let i = 0; i < indices.length; i++) {
    const first = indices[i]!
    while (indices[i + 1] === indices[i]! + 1) i++
    const last = indices[i]!
    ranges.push(first === last ? circledStep(first) : `${circledStep(first)}–${circledStep(last)}`)
  }
  return ranges.join('、')
}
