import { ref } from 'vue'
import { defineStore } from 'pinia'

import {
  exportsApi,
  type DownloadedJobFile,
  type ReportContext,
  type ReportFileDeleteResult,
  type ReportType,
  type ScoreExcelOptions,
} from '../api/exports'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../api/jobs'
import { createExamResourceRead } from './exam-resource-read'
import { useJobStore } from './jobs'

export interface FileCenterApi {
  getReportContext(
    sessionId: number,
    page?: number,
    pageSize?: number,
    signal?: AbortSignal,
  ): Promise<ReportContext>
  submitReport(
    sessionId: number,
    reportType: ReportType,
    forceRegenerate?: boolean,
    excelOptions?: ScoreExcelOptions,
    signal?: AbortSignal,
  ): Promise<JobResponse>
  downloadJobFile(id: number): Promise<DownloadedJobFile>
  deleteReportFile(
    sessionId: number,
    jobId: number,
    signal?: AbortSignal,
  ): Promise<ReportFileDeleteResult>
}

export const useFileCenterStore = defineStore('file-center', () => {
  const reportContext = ref<ReportContext | null>(null)
  const submittingKey = ref<string | null>(null)

  const read = createExamResourceRead<ReportContext>({
    clear: () => { reportContext.value = null },
    apply(nextReports) {
      reportContext.value = nextReports
      const jobStore = useJobStore()
      for (const job of nextReports.jobs) {
        if (!TERMINAL_JOB_STATUSES.has(job.status)) jobStore.track(job)
      }
      return nextReports.jobs.length > 0 ? 'ready' : 'empty'
    },
    errorMessage: () => '文件登记簿暂时无法更新，请稍后重试。',
  })

  function load(
    nextSessionId: number,
    api: FileCenterApi = exportsApi,
  ) {
    return read.load(nextSessionId, signal => api.getReportContext(nextSessionId, 1, 100, signal))
  }

  async function submitReport(
    nextSessionId: number,
    reportType: ReportType,
    forceRegenerate: boolean,
    excelOptions: ScoreExcelOptions | undefined = undefined,
    api: FileCenterApi = exportsApi,
  ): Promise<JobResponse> {
    const key = `report:${reportType}`
    if (submittingKey.value === key) throw new Error('Report submission is already in progress')
    submittingKey.value = key
    try {
      const job = excelOptions === undefined
        ? await api.submitReport(
          nextSessionId,
          reportType,
          forceRegenerate,
        )
        : await api.submitReport(
          nextSessionId,
          reportType,
          forceRegenerate,
          excelOptions,
        )
      useJobStore().track(job)
      return job
    } finally {
      if (submittingKey.value === key) submittingKey.value = null
    }
  }

  async function download(
    jobId: number,
    api: FileCenterApi = exportsApi,
  ): Promise<DownloadedJobFile> {
    return api.downloadJobFile(jobId)
  }

  async function deleteReport(
    jobId: number,
    api: FileCenterApi = exportsApi,
    stillInView: () => boolean = () => true,
  ): Promise<ReportFileDeleteResult> {
    const currentSessionId = read.sessionId.value
    if (currentSessionId === null) throw new Error('No session selected')
    const inSameScope = read.captureScope()
    const result = await api.deleteReportFile(currentSessionId, jobId)
    if (inSameScope() && stillInView()) await load(currentSessionId, api)
    return result
  }

  async function cancelTrackedJob(
    jobId: number,
    canceller: (id: number) => Promise<void> = (id) => useJobStore().cancel(id),
  ): Promise<void> {
    await canceller(jobId)
  }

  function reset(): void {
    read.reset()
    submittingKey.value = null
  }

  return {
    ...read,
    reportContext,
    submittingKey,
    load,
    submitReport,
    download,
    deleteReport,
    cancelTrackedJob,
    reset,
  }
})
