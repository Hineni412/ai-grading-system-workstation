import { ref } from 'vue'

export interface StudentStuckChainTarget {
  studentId: string
  keyStep: string
  volumeId?: string | null
}

export const studentStuckChainTarget = ref<StudentStuckChainTarget | null>(null)

export function openStudentStuckChain(studentId: string | number, keyStep = '', volumeId?: string | null): void {
  studentStuckChainTarget.value = { studentId: String(studentId), keyStep, volumeId }
}
