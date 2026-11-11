import { ref } from 'vue'

export interface StudentStuckChainTarget {
  studentId: string
  keyStep: string
}

export const studentStuckChainTarget = ref<StudentStuckChainTarget | null>(null)

export function openStudentStuckChain(studentId: string | number, keyStep = ''): void {
  studentStuckChainTarget.value = { studentId: String(studentId), keyStep }
}
