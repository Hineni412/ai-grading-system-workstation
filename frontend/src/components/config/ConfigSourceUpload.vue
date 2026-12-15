<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { FileText, TriangleAlert, Upload } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'

import {
  createClientRequestToken,
  fetchActiveConfigSource,
  uploadConfigSource,
  type ConfigSource,
} from '../../api/config-workspace'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useConfirm } from '../../composables/useConfirm'
import { useConfigWorkspaceStore } from '../../stores/config-workspace'
import { useJobStore } from '../../stores/jobs'
import { formatBytes } from '../../lib/format'

const MAX_SOURCE_BYTES = 200 * 1024 * 1024

const props = withDefaults(defineProps<{
  sessionId: number
  importLayout?: boolean
  source?: ConfigSource | null
  uploader?: typeof uploadConfigSource
  beforeUpload?: () => boolean | Promise<boolean>
  activeSourceLoader?: (sessionId: number) => Promise<ConfigSource>
}>(), {
  source: null,
  beforeUpload: () => true,
  activeSourceLoader: fetchActiveConfigSource,
})

const emit = defineEmits<{
  uploaded: [source: ConfigSource]
}>()

const replacing = ref(false)
const chooseButton = ref<InstanceType<typeof AppButton> | null>(null)
const replaceButton = ref<InstanceType<typeof AppButton> | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const selectedFiles = ref<File[]>([])
const uploadMethod = ref<'local' | 'whole_paper' | null>(null)
const uploading = computed(() => uploadMethod.value !== null)
const readToken = ref('')
const readCountRequired = ref(false)
const readCount = ref<number>()
const readStorageKey = `config-source-read:${props.sessionId}`
const errorMessage = ref('')
const { confirm } = useConfirm()
const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const fileAccept = '.docx,.pdf,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const selectionError = computed(() => {
  const files = selectedFiles.value
  if (files.length > 2) return '最多可上传 2 个文件，请重新选择。'
  if (files.some(file => !/\.(docx|pdf)$/i.test(file.name))) {
    return '只支持 DOCX 或 PDF 文件。旧版 DOC 请先另存为 DOCX。'
  }
  return files.reduce((total, file) => total + file.size, 0) > MAX_SOURCE_BYTES
    ? '文件合计不能超过 200 MiB。' : ''
})
const addingFile = computed(() => selectedFiles.value.length === 1 && !selectionError.value)
const chooseLabel = computed(() => {
  if (addingFile.value) return '添加文件'
  return selectedFiles.value.length ? '重新选择' : '选择文件'
})
const sourceFileNames = computed(() => {
  const source = props.source
  if (!source) return ''
  return source.answer_filename
    ? `试卷 ${source.safe_filename} · 答案 ${source.answer_filename}`
    : source.safe_filename
})
const sourceAnsweredCount = computed(() => (props.source?.questions ?? [])
  .filter((question) => question.answer_present).length)
const wordNumberingReminder = computed(() => {
  const source = props.source
  if (source?.suffix !== '.docx' || source.read_method === 'whole_paper' || source.questions.length === 0) return ''

  const messages: string[] = []
  if (source.printed_question_count != null && source.printed_question_count !== source.questions.length) {
    messages.push(`原卷标有 ${source.printed_question_count} 题，实际拆出 ${source.questions.length} 题。`)
  }
  const numbers = source.questions.map(({ question_id }) => Number(question_id.match(/^Q(\d+)$/)?.[1]))
    .filter(Number.isSafeInteger).sort((a, b) => a - b)
  if (numbers.some((number, index) => number !== (numbers[index - 1] ?? 0) + 1)) {
    messages.push('拆出的题号有跳号或未从第 1 题开始。')
  }
  return messages.length ? [...messages, '如已按原卷删题，可直接继续，系统沿用实际题号。'].join('') : ''
})
const activeGeneration = computed(() => {
  const current = configStore.jobId === null ? null : jobStore.jobs[configStore.jobId]
  return current?.job_type === 'config_generation'
    && current.payload.session_id === props.sessionId
    && !['succeeded', 'failed', 'cancelled'].includes(current.status)
})
const workspaceLocked = computed(() => configStore.hasPendingSubmission || activeGeneration.value)
const fileControlsLocked = computed(() => uploading.value || workspaceLocked.value)
const submitDisabled = computed(() => fileControlsLocked.value
  || selectedFiles.value.length === 0 || Boolean(selectionError.value))

function acceptSource(source: ConfigSource, expectedCount?: number): void {
  emit('uploaded', source)
  if (expectedCount !== undefined) configStore.setExpectedQuestionCount(expectedCount)
  cancelSelection(false)
  void nextTick(() => {
    if (!document.getElementById('config-source-stage')?.getClientRects().length) return
    const target = document.getElementById('config-expected-question-count') ?? document.getElementById('question-review-title')
    target?.focus({ preventScroll: true })
  })
}

function looksLikeAnswerFile(file: File): boolean {
  return /答案|评分标准|answer/i.test(file.name) && !/(?:含|附|无)(?:参考)?答案/.test(file.name)
}

function selectedFileSignature(): string {
  return JSON.stringify(selectedFiles.value.map(({ name, size, lastModified }) => [name, size, lastModified]))
}

function restoreReadToken(): void {
  readToken.value = ''
  readCountRequired.value = false
  readCount.value = undefined
  try {
    const saved = JSON.parse(sessionStorage.getItem(readStorageKey) ?? 'null')
    if (saved?.files === selectedFileSignature() && /^[0-9a-f]{32}$/.test(saved.token)) {
      readToken.value = saved.token
    }
  } catch {
    // The current selection can still keep its token in memory.
  }
}

function selectFiles(files: FileList | null | undefined): void {
  if (fileControlsLocked.value || !files?.length) return
  const next = Array.from(files)
  if (addingFile.value && next.length === 1) next.unshift(...selectedFiles.value)
  const [first, second] = next
  if (next.length === 2 && first && second && looksLikeAnswerFile(first) && !looksLikeAnswerFile(second)) {
    next.reverse()
  }
  selectedFiles.value = next
  restoreReadToken()
  errorMessage.value = ''
}

function onFileChange(event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  selectFiles(input.files)
  input.value = ''
}

function swapFiles(): void {
  selectedFiles.value = [...selectedFiles.value].reverse()
  restoreReadToken()
  errorMessage.value = ''
}

function removeFile(index: number): void {
  if (fileControlsLocked.value || selectedFiles.value.length !== 2) return
  selectedFiles.value.splice(index, 1)
  restoreReadToken()
  errorMessage.value = ''
  void nextTick(() => chooseButton.value?.focus())
}

async function replaceFiles(): Promise<void> {
  replacing.value = true
  await nextTick()
  chooseButton.value?.focus()
}

function cancelSelection(restoreFocus = true): void {
  if (readToken.value) {
    try {
      sessionStorage.removeItem(readStorageKey)
    } catch {
      // Storage can be disabled by the browser.
    }
  }
  selectedFiles.value = []
  readToken.value = ''
  readCountRequired.value = false
  readCount.value = undefined
  errorMessage.value = ''
  replacing.value = false
  if (restoreFocus) void nextTick(() => (replaceButton.value ?? chooseButton.value)?.focus())
}

async function submit(method: 'local' | 'whole_paper' = 'local'): Promise<void> {
  const upload = props.uploader ?? uploadConfigSource
  const [file, answerFile] = selectedFiles.value
  if (!file || submitDisabled.value) return
  const receiving = Boolean(readToken.value)
  const expectedCount = readCount.value
  if (method === 'whole_paper' && readCountRequired.value && expectedCount === undefined) return
  uploadMethod.value = method
  try {
    if (!await props.beforeUpload()) return
    if (method === 'whole_paper' && !readToken.value) {
      if (!await confirm({
        title: '用 AI 整卷识读？',
        message: `将把${answerFile ? '这份试卷与答案' : '这个文件'}一次发送给内容生成模型，可能产生一次模型调用费用。返回后请逐题核对，后续 AI 分析单独确认。`,
        confirmLabel: '确认整卷识读',
      })) return
      readToken.value = createClientRequestToken()
      try {
        sessionStorage.setItem(readStorageKey, JSON.stringify({ token: readToken.value, files: selectedFileSignature() }))
      } catch {
        // Keep the same token for this selection even without session storage.
      }
    }
    errorMessage.value = ''
    if (method === 'whole_paper') {
      const read = receiving
        ? { action: 'receive', token: readToken.value, expectedCount } satisfies Parameters<typeof uploadConfigSource>[3]
        : { action: 'start', token: readToken.value } satisfies Parameters<typeof uploadConfigSource>[3]
      acceptSource(await upload(props.sessionId, file, answerFile, read), expectedCount)
    } else {
      acceptSource(await upload(props.sessionId, file, answerFile))
    }
  } catch (error) {
    if (method === 'whole_paper' && isAmbiguousWriteError(error)) {
      errorMessage.value = '整卷识读结果尚未确认。可保持文件选择，点击「接收本次识读」继续。'
    } else if (isAmbiguousWriteError(error)) {
      try {
        const active = await props.activeSourceLoader(props.sessionId)
        if (active.source_id !== props.source?.source_id
          || active.source_revision !== props.source?.source_revision) {
          acceptSource(active)
          return
        }
      } catch {
        // Fall through to the unconfirmed-result message below.
      }
      errorMessage.value = '上传结果尚未确认，请刷新页面核对当前试卷来源后再决定是否重新上传。'
    } else {
      // 已知的拆题失败（题号重复、缺裁图、答案文件对不上等）带可执行提示，
      // 直接展示给教师；其余失败保持原有通用文案。
      const parseMessage = error instanceof ApiError
        && error.code === 'config_source_invalid'
        && typeof error.details?.reason === 'string'
        ? error.message : ''
      readCountRequired.value = method === 'whole_paper' && error instanceof ApiError
        && error.details?.reason === 'whole_paper_question_count'
      const kept = props.source === null ? '' : '当前试卷来源已保留。'
      errorMessage.value = parseMessage
        ? `${parseMessage}${kept ? ` ${kept}` : ''}`
        : (props.source === null
          ? '文件未接收成功。请选择文件后重新上传。'
          : '新文件未接收成功，当前试卷来源已保留。')
    }
  } finally {
    uploadMethod.value = null
  }
}

function updateReadCount(event: Event): void {
  const input = event.currentTarget
  if (!(input instanceof HTMLInputElement)) return
  const count = input.valueAsNumber
  readCount.value = Number.isInteger(count) && count >= 1 && count <= 500 ? count : undefined
}
</script>

<template>
  <section class="config-source" tabindex="-1" :class="{ 'import-source': importLayout }" aria-label="上传与拆题">
    <div v-if="source && !replacing" class="config-source__compact" :class="{ 'import-file-summary': importLayout }">
      <FileText v-if="importLayout" aria-hidden="true" />
      <div :class="importLayout ? 'import-file-summary__names' : 'config-source__summary'">
        <strong>{{ sourceFileNames }}</strong>
        <p>
          {{ source.questions.length }} 题 · 已对应答案 {{ sourceAnsweredCount }} 题
          <template v-if="source.read_method === 'whole_paper'"> · AI 整卷识读</template>
          <template v-if="!importLayout && !source.answer_filename"> · {{ formatBytes(source.size_bytes) }}</template>
        </p>
      </div>
      <AppButton ref="replaceButton" :variant="importLayout ? 'ghost' : 'secondary'" :disabled="fileControlsLocked" @click="replaceFiles">
        更换文件
      </AppButton>
      <div v-if="source.printed_question_count == null && (source.suffix === '.pdf' || source.read_method === 'whole_paper')"
        class="config-source__question-count app-notice">
        <label for="config-expected-question-count">原卷总题数</label>
        <input id="config-expected-question-count" class="app-input"
          type="number" min="1" max="500" step="1" :value="configStore.expectedQuestionCount"
          aria-required="true" aria-describedby="config-expected-question-count-help"
          :aria-invalid="configStore.expectedQuestionCount !== undefined && configStore.expectedQuestionCount !== source.questions.length"
          @input="configStore.setExpectedQuestionCount(($event.target as HTMLInputElement).valueAsNumber)" />
        <span id="config-expected-question-count-help" role="status">
          <template v-if="configStore.expectedQuestionCount === undefined">
            <TriangleAlert :size="15" aria-hidden="true" />请按原卷或答题卡填写总题数
          </template>
          <template v-else-if="configStore.expectedQuestionCount !== source.questions.length">
            <TriangleAlert :size="15" aria-hidden="true" />与拆出的 {{ source.questions.length }} 题不符，请核对
          </template>
        </span>
      </div>
      <FeedbackBanner v-if="wordNumberingReminder" tone="warning"
        title="核对 Word 题数与题号" :description="wordNumberingReminder" />
    </div>

    <form v-else @submit.prevent="submit('local')">
      <input ref="fileInput" type="file" hidden :accept="fileAccept" :multiple="!addingFile"
        :disabled="fileControlsLocked" @change="onFileChange">
      <div class="config-source__compact">
        <div
          class="config-source__picker config-source__compact"
          :class="{ 'config-source__picker--drop': selectedFiles.length === 0 }"
          @dragover.prevent
          @drop.prevent="selectFiles($event.dataTransfer?.files)"
        >
          <component :is="selectedFiles.length ? FileText : Upload" aria-hidden="true" />
          <div class="config-source__selection">
            <div aria-live="polite">
              <p v-if="selectedFiles.length === 0">
                试卷与答案可合成 1 个文件，或分成 2 个文件。可拖入 DOCX 或 PDF，合计最多 200 MiB。
              </p>
              <p v-else-if="selectedFiles.length > 2">已选择 {{ selectedFiles.length }} 个文件</p>
              <template v-else>
                <p v-for="(file, index) in selectedFiles" :key="index" class="config-source__file">
                  <span>{{ selectedFiles.length === 1 ? '已选文件' : index === 0 ? '试卷' : '答案' }}</span>
                  <strong>{{ file.name }}</strong>
                  <AppIconButton v-if="selectedFiles.length === 2" size="compact" icon="close"
                    :label="index === 0 ? '移除所选试卷' : '移除所选答案'" :disabled="fileControlsLocked"
                    @click="removeFile(index)" />
                </p>
                <p v-if="addingFile">答案单独存放时，请再添加另一个文件。</p>
              </template>
            </div>
            <p v-if="selectionError" class="config-source__selection-error" role="alert">{{ selectionError }}</p>
          </div>
          <AppButton v-if="selectedFiles.length === 2" variant="ghost" size="small" aria-label="互换试卷与答案"
            :disabled="fileControlsLocked" @click="swapFiles">互换</AppButton>
          <AppButton ref="chooseButton" :variant="selectedFiles.length ? 'secondary' : 'primary'"
            :disabled="fileControlsLocked" @click="fileInput?.click()">{{ chooseLabel }}</AppButton>
        </div>
        <div v-if="selectedFiles.length || replacing" class="config-source__compact">
          <AppButton variant="ghost" :disabled="uploading" @click="cancelSelection()">{{ replacing ? '取消' : '清除选择' }}</AppButton>
          <AppButton v-if="selectedFiles.length" variant="secondary" :loading="uploadMethod === 'whole_paper'"
            :disabled="submitDisabled || (readCountRequired && readCount === undefined)" @click="submit('whole_paper')">
            {{ readToken ? '接收本次识读' : 'AI 整卷识读' }}
          </AppButton>
          <AppButton v-if="selectedFiles.length" type="submit" variant="primary" :loading="uploadMethod === 'local'" :disabled="submitDisabled">
            {{ errorMessage ? '重新上传并拆题' : '上传并拆题' }}
          </AppButton>
        </div>
      </div>

      <div class="config-notice-row config-source__notices">
        <p v-if="source" class="config-source__current app-notice">当前来源 {{ sourceFileNames }}</p>
        <FeedbackBanner v-if="errorMessage" tone="error" :description="errorMessage" />
        <div v-if="readCountRequired" class="config-source__question-count app-notice">
          <label for="config-read-question-count">原卷总题数</label>
          <input id="config-read-question-count" class="app-input" type="number" min="1" max="500" step="1"
            :disabled="uploading" :value="readCount" aria-describedby="config-read-question-count-help"
            @input="updateReadCount" @keydown.enter.prevent="submit('whole_paper')" />
          <span id="config-read-question-count-help">按原卷填写，接收已保存的识读结果</span>
        </div>
        <div v-if="uploading" class="config-source__progress app-notice" role="status" aria-live="polite">
          <progress v-if="!importLayout" aria-label="上传并拆题进度" />
          <span>{{ uploadMethod === 'whole_paper' ? '正在处理整卷识读，请保持页面打开…' : '正在上传并拆题，请保持页面打开…' }}</span>
        </div>
      </div>
    </form>
  </section>
</template>
