import { ref } from 'vue'
import { defineStore } from 'pinia'

import { ApiError } from '../api/errors'
import {
  fetchResultsCenter,
  type ResultsCenterResponse,
} from '../api/results-center'
import { createExamResourceRead } from './exam-resource-read'

export type ResultsCenterLoader = (
  sessionId: number,
  signal: AbortSignal,
) => Promise<ResultsCenterResponse>

export interface ReviewNavigation {
  sessionId: number
  studentIds: number[]
}

export interface ResultsViewState {
  sessionId: number
  fullPath: string
  searchQuery: string
  selectedClass: string | null
  matrixSort: {
    key: 'student' | 'total' | 'question'
    direction: 'ascending' | 'descending'
    questionId: string | null
  }
  scrollTop: number
  scrollLeft: number
  matrixScrollTop: number
  matrixScrollLeft: number
}

function isCancelled(error: unknown): boolean {
  return (
    (typeof error === 'object'
      && error !== null
      && 'name' in error
      && error.name === 'AbortError')
    || (error instanceof ApiError && error.kind === 'cancelled')
  )
}

export const useResultsCenterStore = defineStore('results-center', () => {
  const results = ref<ResultsCenterResponse | null>(null)
  const viewState = ref<ResultsViewState | null>(null)
  const reportReturn = ref<{sessionId: number; studentId: number; reportSessionId: number} | null>(null)
  const reviewNavigation = ref<ReviewNavigation | null>(null)

  const read = createExamResourceRead<ResultsCenterResponse>({
    clear: () => { results.value = null },
    apply(loaded, sessionId) {
      if (loaded.session_id !== sessionId) throw new Error('Results center scope mismatch')
      // 内容一致的刷新沿用旧对象，下游按对象身份区分「数据变了」与「只是重查」。
      if (results.value === null || JSON.stringify(results.value) !== JSON.stringify(loaded)) {
        results.value = loaded
      }
      return loaded.students.length === 0 ? 'empty' : 'ready'
    },
    errorMessage: error => error instanceof ApiError && error.message.trim()
      ? error.message
      : '当前考试的成绩暂时无法读取，请稍后重试。',
    isCancelled,
  })

  function reset(): void {
    read.reset()
    viewState.value = null
    reviewNavigation.value = null
    reportReturn.value = null
  }

  function setReviewNavigation(value: ReviewNavigation | null): void {
    reviewNavigation.value = value
  }

  function load(
    nextSessionId: number,
    loader: ResultsCenterLoader = fetchResultsCenter,
  ) {
    return read.load(nextSessionId, signal => loader(nextSessionId, signal))
  }

  return {
    ...read,
    results,
    viewState,
    reviewNavigation,
    reportReturn,
    setReviewNavigation,
    load,
    reset,
  }
})
