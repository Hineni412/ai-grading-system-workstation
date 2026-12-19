import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { apiClient } from '../api/client'
import { isAmbiguousWriteError } from '../api/errors'
import { TERMINAL_JOB_STATUSES } from '../api/jobs'
import { questionBankApi } from '../api/question-bank'
import { useJobStore } from './jobs'

interface Entry {
  name: string
  file?: File
  state: 'scan' | 'ready' | 'skip' | 'error' | 'sending' | 'sent' | 'unknown'
  label: string
  jobId?: number
  existing?: number
  hash?: string
  request?: string
  answer?: string
  asPaper?: boolean
  auxiliary?: boolean
}

interface FileRole { role: 'paper' | 'card' | 'rubric' | 'answer' | 'unknown'; stem: string }

async function upload(row: Entry) {
  const file = row.file!
  const chunk = 4 * 1024 * 1024
  if (!row.hash || file.size <= chunk) return (await questionBankApi.stageImport(file)).upload_id
  const key = 'paper-upload:' + row.hash
  let token = ''
  try { token = localStorage.getItem(key) || '' } catch { /* in-memory progress */ }
  async function part(offset: number, end: number) {
    const query = new URLSearchParams({ filename: file.name, size: String(file.size),
      digest: row.hash!, token, offset: String(offset) })
    return apiClient.request('/api/question-bank/import-parts?' + query, {
      method: 'POST', rawBody: file.slice(offset, end), timeoutMs: 120_000,
      decode: value => {
        const v = value as { token: string; offset: number }
        if (!/^[a-f0-9]{32}$/.test(v.token) || !Number.isSafeInteger(v.offset)
          || v.offset < 0 || v.offset > file.size) throw new Error('Invalid upload progress')
        return v
      },
    })
  }
  let state
  try { state = await part(0, 0) }
  catch (error) {
    if (!token || (error as { status?: number }).status !== 409) throw error
    token = ''
    state = await part(0, 0)
  }
  token = state.token
  try { localStorage.setItem(key, token) } catch { /* current selection still works */ }
  while (state.offset < file.size) {
    const offset = state.offset
    row.label = '正在上传 ' + Math.floor(100 * offset / file.size) + '%'
    state = await part(offset, offset + chunk)
    if (state.offset <= offset) throw new Error('Upload stalled')
  }
  return token
}

async function prepare(rows: Entry[], batch: Entry[]) {
  for (const row of rows) {
    if (row.request || row.jobId) continue
    row.state = 'sending'
    row.label = '正在上传'
    try {
      const uploadId = await upload(row)
      row.request = (await questionBankApi.createImportRequest(uploadId)).request_id
      row.label = '识别文件用途'
      if (row.hash) {
        try { localStorage.removeItem('paper-upload:' + row.hash) } catch { /* optional */ }
      }
    } catch {
      row.state = 'error'
      row.label = '上传中断，可重试'
    }
  }
  // A resumed paper must still see the answer staged before the interruption.
  const candidates = batch.filter(row => row.request && !row.asPaper && !row.jobId)
  const roles: Record<string, FileRole> = {}
  for (let i = 0; i < candidates.length; i += 100) {
    try {
      Object.assign(roles, await apiClient.request('/api/question-bank/import-roles', {
        method: 'POST', body: candidates.slice(i, i + 100).map(row => row.request),
        readOnly: true, timeoutMs: 120_000, decode: value => value as Record<string, FileRole>,
      }))
    } catch { /* Each job checks the file again before importing. */ }
  }
  const folder = (row: Entry) => row.name.slice(0, row.name.lastIndexOf('/') + 1)
  for (const row of candidates) {
    const info = roles[row.request!]
    if (!info || info.role === 'paper') continue
    row.auxiliary = true
    row.state = 'skip'
    row.label = { card: '答题卡，已跳过', rubric: '评分材料', answer: '独立答案，未匹配原卷',
      unknown: '用途不明，暂未入库' }[info.role]
    if (info.role !== 'answer') continue
    const siblings = candidates.filter(t => folder(t) === folder(row) && roles[t.request!]?.stem === info.stem)
    const papers = siblings.filter(t => roles[t.request!]?.role === 'paper')
    if (papers.length === 1 && siblings.filter(t => roles[t.request!]?.role === 'answer').length === 1) {
      papers[0]!.answer = row.request
      row.label = '配套答案 · ' + papers[0]!.name.split('/').pop()
    }
  }
}

export const usePaperImport = defineStore('paper-import', () => {
  const jobs = useJobStore()
  const rows = ref<Entry[]>([])
  const scanning = ref(false)
  const sending = ref(false)
  const started = ref(false)
  const ignored = ref(0)
  const volume = ref('')
  const remaining = ref<Record<number, number>>({})
  const visible = ref(false)
  const ready = computed(() => rows.value.filter(row => row.state === 'ready').length)
  const results = computed(() => rows.value.map((row, index) => {
    const job = row.jobId ? jobs.jobs[row.jobId] : undefined
    const done = job && TERMINAL_JOB_STATUSES.has(job.status)
    const file = done && Array.isArray(job.result.files) ? job.result.files[0] : undefined
    const imported = ['imported', 'needs_review'].includes(file?.status)
    const auxiliary = Boolean(row.auxiliary || file?.status === 'auxiliary')
    const skipped = auxiliary || file?.status === 'duplicate' || row.state === 'skip'
    const failed = row.state === 'error' || row.state === 'unknown' || Boolean(done && !imported && !skipped)
    const retryable = Boolean((row.state === 'error' && row.file) || (failed && row.state !== 'unknown'
      && (job?.result.retryable || job?.status === 'cancelled' || (job?.status === 'failed'
        && job.error !== 'question import request is unavailable'))))
    const issues = imported ? remaining.value[Number(file.paper_id)] ?? Number(file.review_reasons?.length || 0) : 0
    const label = auxiliary ? file?.message || row.label : imported ? '已入库' : skipped && file ? '库中已存在' :
      done ? file?.status === 'needs_ocr' ? '未能识别文字' : file?.status === 'no_questions' ? '未提取到题目'
        : job.status === 'cancelled' ? '已取消' : '导入失败'
      : job?.status === 'running' ? '正在解析' : row.label
    const note = imported ? [file.companion === 'matched' ? '已匹配配套答案' :
      file.companion === 'unmatched' ? '答案未能安全匹配，已单独导入原卷' : '', file.message].filter(Boolean).join(' · ') : ''
    return { index, name: row.name, imported, skipped, failed, retryable, label, issues, auxiliary, note,
      paper: Number(file?.paper_id || row.existing || 0), questions: imported ? Number(file.question_count) : 0 }
  }))
  const running = computed(() => scanning.value || sending.value || (started.value &&
    results.value.some(item => !(item.imported || item.failed || item.skipped))))
  const totals = computed(() => {
    const list = results.value
    return {
      saved: list.filter(item => item.imported).length,
      skipped: list.filter(item => item.skipped).length,
      auxiliary: list.filter(item => item.auxiliary).length,
      errors: list.filter(item => item.failed).length,
      retry: list.filter(item => item.retryable).length,
      issues: list.reduce((n, item) => n + item.issues, 0),
      questions: list.reduce((n, item) => n + item.questions, 0),
    }
  })

  function reset() {
    if (running.value) return
    rows.value = []
    remaining.value = {}
    started.value = false
    ignored.value = 0
  }

  async function scan(files: File[]) {
    if (!files.length || running.value) return
    reset()
    scanning.value = true
    try {
      for (const file of files) {
        if (!/\.(docx|pdf)$/i.test(file.name) || file.name.startsWith('~$')) { ignored.value++; continue }
        const error = !file.size ? '空文件' : file.size > 200 * 1024 * 1024 ? '超过 200 MB' : ''
        rows.value.push({ name: file.webkitRelativePath || file.name, file: error ? undefined : file,
          state: error ? 'error' : 'scan', label: error || '检查重复…' })
      }
      const byDigest = new Map<string, Entry>()
      for (const row of rows.value) {
        if (!row.file) continue
        try {
          if (globalThis.crypto?.subtle) {
            const hash = await crypto.subtle.digest('SHA-256', await row.file.arrayBuffer())
            const key = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('')
            if (byDigest.has(key)) {
              row.state = 'skip'
              row.label = '本批重复'
              row.file = undefined
              continue
            }
            byDigest.set(key, row)
            row.hash = key
          }
          row.state = 'ready'
          row.label = '待导入'
        } catch {
          row.state = 'error'
          row.label = '文件读取失败'
        }
      }
      const keys = [...byDigest.keys()]
      for (let i = 0; i < keys.length; i += 500) {
        try {
          const matches = await apiClient.request('/api/question-bank/import-fingerprints', {
            method: 'POST', body: keys.slice(i, i + 500), readOnly: true,
            decode: raw => raw as Record<string, number>,
          })
          for (const [key, id] of Object.entries(matches)) {
            const row = byDigest.get(key)
            if (row && Number.isSafeInteger(id) && id > 0) {
              row.existing = id
              row.state = 'skip'
              row.label = '库中已存在'
              row.file = undefined
            }
          }
        } catch { break } // Importer rechecks the hash under the write lock.
      }
    } finally { scanning.value = false }
  }

  async function start(retry = false, only?: number) {
    if (running.value) return
    const selected = retry ? results.value.filter(item => item.retryable && (only == null || item.index === only))
      .map(item => rows.value[item.index]!) : rows.value.filter(row => row.state === 'ready')
    if (!selected.length) return
    sending.value = true
    started.value = true
    const selectedVolume = volume.value || undefined
    try {
      await prepare(selected, rows.value)
      for (const row of selected) {
        if (row.auxiliary || (!row.jobId && !row.request)) continue
        row.state = 'sending'
        row.label = '正在上传'
        try {
          let job
          if (row.jobId) {
            job = await questionBankApi.retryImport(row.jobId)
          } else {
            job = await questionBankApi.submitImportJob(row.request!, selectedVolume, undefined,
              { answer_request_id: row.answer, as_paper: row.asPaper })
          }
          jobs.track(job, { announce: !visible.value })
          row.jobId = job.id
          row.file = undefined
          row.state = 'sent'
          row.label = '排队中'
        } catch (error) {
          const uncertain = isAmbiguousWriteError(error)
          row.state = uncertain ? 'unknown' : 'error'
          row.label = uncertain ? '提交结果不明，请查看任务记录' : '提交失败'
        }
      }
    } finally { sending.value = false }
  }
  function importAsPaper(index: number) {
    const row = rows.value[index]
    if (!row?.request || running.value) return
    row.auxiliary = false
    row.asPaper = true
    row.jobId = undefined
    row.state = 'ready'
    started.value = false
    return start()
  }
  return { rows, scan, scanning, volume, ready, started, start, reset, ignored, visible, running, results, totals, remaining, importAsPaper }
})
