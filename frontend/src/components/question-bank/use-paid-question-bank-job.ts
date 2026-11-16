import { onBeforeUnmount, ref, shallowRef } from 'vue'
import { ApiError, isAmbiguousWriteError, isAuthoritativeNotFoundError } from '../../api/errors'
import type { JobResponse } from '../../api/jobs'
import { questionBankApi, type QuestionBankSubmittedJobType } from '../../api/question-bank'
import { isRecord } from '../../api/validation'
import { useJobStore } from '../../stores/jobs'

export function isQuestionIdList(value: unknown): value is number[] {
  return Array.isArray(value) && value.length > 0
    && value.every(id => Number.isSafeInteger(id) && id > 0)
}

export function matchesSubmittedQuestionIds(job: JobResponse, ids: number[]): boolean {
  const saved = job.payload.question_ids
  if (!isQuestionIdList(saved)) return false
  const expected = new Set(ids)
  return saved.length === expected.size && saved.every(id => expected.delete(id))
}

interface PendingJob<Input> {
  key: string
  raw: string
  token: string
  input: Input
}

export function usePaidQuestionBankJob<Input extends object>(options: {
  storageKey: () => string
  jobType: QuestionBankSubmittedJobType
  readInput: (saved: Record<string, unknown>) => Input | null
  submit: (input: Input, token: string) => Promise<JobResponse>
  matchesRequest: (job: JobResponse, input: Input, token: string) => boolean
  onJob: (job: JobResponse, input: Input, token: string) => void
  onRejection: (error: unknown) => void
  onSettledElsewhere: () => void
}) {
  const jobs = useJobStore()
  const pending = shallowRef<PendingJob<Input> | null>(null)
  const action = ref<'submitting' | 'checking' | null>(null)
  const notice = ref('')
  let view: AbortController | null = null

  function restore() {
    const key = options.storageKey()
    const raw = localStorage.getItem(key)
    let restored: PendingJob<Input> | null = null
    if (raw) {
      try {
        const saved: unknown = JSON.parse(raw)
        if (isRecord(saved) && typeof saved.token === 'string' && /^[0-9a-f]{32}$/.test(saved.token)) {
          const input = options.readInput(saved)
          if (input) restored = { key, raw, token: saved.token, input }
        }
      } catch {
        // 旧记录无法解析时，仍允许重新查看与确认当前清单。
      }
    }
    action.value = null
    pending.value = restored
    notice.value = restored ? '上次提交结果尚待核对。请找回本次任务。' : ''
    return restored
  }

  function reset(open: boolean) {
    view?.abort()
    view = open ? new AbortController() : null
    return restore()
  }

  function viewSignal() { return view?.signal }
  onBeforeUnmount(() => {
    view?.abort()
    view = null
  })

  function isDisplayed(request: PendingJob<Input>) {
    return pending.value?.key === request.key && pending.value.raw === request.raw
  }

  function clearSaved(request: PendingJob<Input>): boolean {
    const displayed = isDisplayed(request)
    const saved = localStorage.getItem(request.key)
    if (saved !== null && saved !== request.raw) {
      if (displayed) restore()
      return false
    }
    if (saved !== null) localStorage.removeItem(request.key)
    if (displayed) {
      pending.value = null
      action.value = null
      notice.value = ''
    }
    return true
  }

  function isOpenFor(request: PendingJob<Input>) {
    return view !== null && isDisplayed(request)
  }

  async function requestJob(nextAction: 'submitting' | 'checking') {
    const signal = viewSignal()
    const request = pending.value
    if (!signal || !request || action.value) return
    const checking = nextAction === 'checking'
    action.value = nextAction
    notice.value = ''
    let job: JobResponse
    try {
      job = checking
        ? await questionBankApi.findSubmittedJob(options.jobType, request.token, signal)
        : await options.submit(request.input, request.token)
    } catch (error) {
      if (checking) {
        if (signal.aborted || !isDisplayed(request)) return
        const notFound = isAuthoritativeNotFoundError(error, 'submitted_question_bank_job_not_found')
        const saved = localStorage.getItem(request.key)
        if ((saved !== null && saved !== request.raw) || (saved === null && notFound)) {
          if (!restore()) options.onSettledElsewhere()
          return
        }
        notice.value = notFound
          ? '暂未查到原任务。已保留原提交，请稍后再查。'
          : '暂时无法核对原任务。已保留原提交，请稍后再查。'
      } else if (isAmbiguousWriteError(error) || (error instanceof ApiError
        && (error.kind === 'contract' || (error.kind === 'server' && error.code !== 'job_type_not_supported')))) {
        if (!signal.aborted && isDisplayed(request)) notice.value = '提交结果尚待核对。请找回本次任务。'
      } else {
        const displayed = isOpenFor(request)
        if (clearSaved(request) && displayed) options.onRejection(error)
      }
      return
    } finally {
      if (!signal.aborted && isDisplayed(request)) action.value = null
    }
    if (checking && (signal.aborted || !isDisplayed(request))) return
    if (job.job_type !== options.jobType || !options.matchesRequest(job, request.input, request.token)) {
      if (isOpenFor(request) && !signal.aborted) {
        notice.value = '返回的任务与原提交不一致。请找回本次任务。'
      }
      return
    }
    const displayed = isOpenFor(request)
    const current = clearSaved(request) && displayed
    jobs.track(job, { announce: !current })
    if (current) options.onJob(job, request.input, request.token)
  }

  function submit(input: Input) {
    if (!view || action.value || pending.value || restore()) return
    const key = options.storageKey()
    const token = crypto.randomUUID().replace(/-/g, '')
    const raw = JSON.stringify({ ...input, token })
    try {
      localStorage.setItem(key, raw)
    } catch {
      notice.value = '暂时无法保存本次确认信息，请稍后重试。'
      return
    }
    pending.value = { key, raw, token, input }
    return requestJob('submitting')
  }

  return { pending, action, notice, reset, viewSignal, submit, find: () => requestJob('checking') }
}
