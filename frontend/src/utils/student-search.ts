import type { StudentSummary } from '../api/students'
import { formatClassName } from './class-label'

interface StudentSearchText {
  student_code?: string | null
  class_name?: string | null
  pinyin_initials?: string | null
  pinyin_full?: string | null
}

export interface StudentSearchOption<Id extends string | number = number> extends StudentSearchText {
  student_id: Id
  student_name: string
}

export interface StudentSearchFilter<Id extends string | number = number> {
  text: string
  studentId: Id | null
}

export const emptyStudentSearch = { text: '', studentId: null } as const
export const studentSearchLimit = 80

export function normalizeStudentSearch(value: string | null | undefined): string {
  return (value ?? '').trim().toLocaleLowerCase('zh-CN')
}

export function matchesStudentText(student: StudentSearchText & ({ name: string } | { student_name: string }), query: string): boolean {
  const term = normalizeStudentSearch(query)
  const name = 'student_name' in student ? student.student_name : student.name
  return !term || [name, student.student_code, student.class_name, formatClassName(student.class_name),
    student.pinyin_initials, student.pinyin_full].some(value => normalizeStudentSearch(value).includes(term))
}

export function matchesStudent<Id extends string | number>(
  student: StudentSearchOption<Id>, filter: StudentSearchFilter<Id>,
): boolean {
  return filter.studentId === null ? matchesStudentText(student, filter.text) : student.student_id === filter.studentId
}

export function rosterSearchOption(student: StudentSummary): StudentSearchOption {
  return { ...student, student_id: student.id, student_name: student.name }
}

export function withRosterPinyin<Student extends { student_id: string; student_name: string; class_id: string }>(
  students: readonly Student[], roster: readonly StudentSummary[],
) {
  const byId = new Map(roster.map(student => [String(student.id), student]))
  return students.map(student => {
    const identity = byId.get(student.student_id)
    return {
      ...student,
      class_name: student.class_id,
      pinyin_initials: identity?.pinyin_initials,
      pinyin_full: identity?.pinyin_full,
    }
  })
}
