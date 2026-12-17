import { assemblyApi, fetchAssemblyExams } from '../../api/assembly'
import { entryRead } from '../../api/entry-read'
import { fetchStudents } from '../../api/students'

export const basketRead = entryRead(signal => assemblyApi.getDraft(signal))
export const rosterRead = entryRead(async signal => {
  const students = await fetchStudents(signal)
  return [...new Set(students.flatMap(student => student.class_name ? [student.class_name] : []))]
    .sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
})

export const examRead = entryRead(async (signal, classes: string[], volume: string) => {
  let pending = false
  const value = await fetchAssemblyExams(classes, volume, signal, marked => { pending = marked },
    { roster_class_ids: classes })
  return { value, pending }
})
