<script setup lang="ts">
import { computed, ref } from 'vue'
import { FileText, Upload, Info } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'

import {
  fetchActiveConfigSource,
  uploadConfigSource,
  type ConfigSource,
} from '../../api/config-workspace'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useConfigWorkspaceStore } from '../../stores/config-workspace'
import { useJobStore } from '../../stores/jobs'
import { formatBytes } from '../../lib/format'

const MAX_SOURCE_BYTES = 200 * 1024 * 1024

const props = withDefaults(defineProps<{
  sessionId: number
  importLayout?: boolean
  source?: ConfigSource | null
  uploader?: (sessionId: number, file: File, answerFile?: File) => Promise<ConfigSource>
  beforeUpload?: () => boolean | Promise<boolean>
  activeSourceLoader?: (sessionId: number) => Promise<ConfigSource>
}>(), {
  source: null,
  uploader: uploadConfigSource,
  beforeUpload: () => true,
  activeSourceLoader: fetchActiveConfigSource,
})

const emit = defineEmits<{
  uploaded: [source: ConfigSource]
  back: []
}>()

const uploadMode = ref<'combined' | 'separate'>('combined')
const replacing = ref(false)
const showForm = computed(() => !props.source || replacing.value)
const fileInput = ref<HTMLInputElement | null>(null)
const answerInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const selectedAnswerFile = ref<File | null>(null)
const uploading = ref(false)
const errorMessage = ref('')
const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const isSeparate = computed(() => uploadMode.value === 'separate')
const fileAccept = '.docx,.pdf,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const selectedFileInvalid = computed(() => selectedFile.value === null
  || validateFile(selectedFile.value) !== '')
const submitDisabled = computed(() => uploading.value || workspaceLocked.value
  || selectedFileInvalid.value
  || (isSeparate.value
    && (selectedAnswerFile.value === null || validateFile(selectedAnswerFile.value) !== '')))
const selectedFileDescription = computed(() => selectedFile.value === null
  ? (isSeparate.value ? '尚未选择试卷文件' : '尚未选择文件')
  : `${selectedFile.value.name} · ${formatBytes(selectedFile.value.size)}`)
const selectedAnswerFileDescription = computed(() => selectedAnswerFile.value === null
  ? '尚未选择答案文件'
  : `${selectedAnswerFile.value.name} · ${formatBytes(selectedAnswerFile.value.size)}`)
const sourceAnsweredCount = computed(() => (props.source?.questions ?? [])
  .filter((question) => question.answer_present).length)
const activeGeneration = computed(() => {
  const current = configStore.jobId === null ? null : jobStore.jobs[configStore.jobId]
  return current?.job_type === 'config_generation'
    && current.payload.session_id === props.sessionId
    && !['succeeded', 'failed', 'cancelled'].includes(current.status)
})
const workspaceLocked = computed(() => configStore.hasPendingSubmission || activeGeneration.value)

function acceptSource(source: ConfigSource): void {
  emit('uploaded', source)
  replacing.value = false
  selectedFile.value = null
  selectedAnswerFile.value = null
  if (fileInput.value) fileInput.value.value = ''
  if (answerInput.value) answerInput.value.value = ''
  errorMessage.value = ''
}

function validateFile(file: File): string {
  if (!/\.(docx|pdf)$/i.test(file.name)) {
    return '只支持 DOCX 或 PDF 文件；旧版 DOC 请先另存为 DOCX。'
  }
  if (file.size > MAX_SOURCE_BYTES) return '文件不能超过 200 MiB。'
  return ''
}

function onFileChange(event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedFile.value = file
  errorMessage.value = file === null ? '' : validateFile(file)
}

function onAnswerFileChange(event: Event): void {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedAnswerFile.value = file
  errorMessage.value = file === null ? '' : validateFile(file)
}

function onDrop(event: DragEvent, answer = false): void {
  if (uploading.value || workspaceLocked.value) return
  const file = event.dataTransfer?.files[0]
  if (!file) return
  if (answer) selectedAnswerFile.value = file
  else selectedFile.value = file
  errorMessage.value = validateFile(file)
}

function setUploadMode(mode: 'combined' | 'separate'): void {
  if (uploadMode.value === mode) return
  uploadMode.value = mode
  clearFile()
}

function chooseFile(): void {
  if (uploading.value || workspaceLocked.value) return
  fileInput.value?.click()
}

function chooseAnswerFile(): void {
  if (uploading.value || workspaceLocked.value) return
  answerInput.value?.click()
}

function clearFile(): void {
  selectedFile.value = null
  selectedAnswerFile.value = null
  if (fileInput.value) fileInput.value.value = ''
  if (answerInput.value) answerInput.value.value = ''
  errorMessage.value = ''
}

function cancelReplace(): void {
  clearFile()
  replacing.value = false
}

async function submit(): Promise<void> {
  const file = selectedFile.value
  const answerFile = isSeparate.value ? selectedAnswerFile.value : null
  if (file === null || uploading.value || workspaceLocked.value) return
  if (isSeparate.value && answerFile === null) return
  const validation = validateFile(file)
    || (answerFile !== null ? validateFile(answerFile) : '')
  if (validation) {
    errorMessage.value = validation
    return
  }
  if (!await props.beforeUpload()) return
  uploading.value = true
  errorMessage.value = ''
  try {
    const accepted = answerFile === null
      ? await props.uploader(props.sessionId, file)
      : await props.uploader(props.sessionId, file, answerFile)
    acceptSource(accepted)
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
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
      const kept = props.source === null ? '' : '当前试卷来源已保留。'
      errorMessage.value = parseMessage
        ? `${parseMessage}${kept ? ` ${kept}` : ''}`
        : (props.source === null
          ? '文件未接收成功。请选择文件后重新上传。'
          : '新文件未接收成功，当前试卷来源已保留。')
    }
  } finally {
    uploading.value = false
  }
}
</script>

<template>
  <section class="config-source" :class="{ 'import-source': importLayout }" aria-label="上传与拆题">
    <form v-if="importLayout" class="import-source__form" @submit.prevent="submit">
      <header class="import-section-heading">
        <div><h2>试卷与参考答案</h2><p>先拆分题目，再核对题干和答案是否对应。</p></div>
        <div v-if="showForm" class="app-segmented" role="group" aria-label="试卷和答案的文件形式">
          <button type="button" :class="{ 'is-active': !isSeparate }" :aria-pressed="!isSeparate"
            :disabled="uploading || workspaceLocked" @click="setUploadMode('combined')">试卷和答案在一个文件</button>
          <button type="button" :class="{ 'is-active': isSeparate }" :aria-pressed="isSeparate"
            :disabled="uploading || workspaceLocked" @click="setUploadMode('separate')">试卷、答案分两个文件</button>
        </div>
      </header>
      <div v-if="source && !showForm" class="import-file-summary">
        <FileText aria-hidden="true" />
        <div class="import-file-summary__names">
          <strong>试卷 {{ source.safe_filename }}<template v-if="source.answer_filename"> · 答案 {{ source.answer_filename }}</template></strong>
          <p>{{ source.questions.length }} 题 · 已对应答案 {{ sourceAnsweredCount }} 题</p>
        </div>
        <AppButton variant="ghost" :disabled="uploading || workspaceLocked" @click="replacing = true">更换文件</AppButton>
      </div>
      <template v-if="showForm">
      <input ref="fileInput" class="config-source__native-input" type="file" :accept="fileAccept"
        :aria-label="isSeparate ? '选择试卷 DOCX 或 PDF' : '选择 DOCX 或 PDF'" :disabled="uploading || workspaceLocked" @change="onFileChange">
      <input ref="answerInput" class="config-source__native-input" type="file" :accept="fileAccept"
        aria-label="选择答案 DOCX 或 PDF" :disabled="uploading || workspaceLocked" @change="onAnswerFileChange">
      <div class="import-source__files" :class="{ 'is-separate': isSeparate }">
        <div class="import-file-picker" :class="{ 'has-file': selectedFile }" @dragover.prevent @drop.prevent="onDrop($event)">
          <component :is="selectedFile ? FileText : Upload" aria-hidden="true" />
          <div><strong>{{ selectedFile?.name ?? (isSeparate ? '上传试卷' : '上传含答案的完整试卷') }}</strong>
            <p v-if="selectedFile">{{ formatBytes(selectedFile.size) }} · 已选择，待上传</p>
            <p v-else>拖入文件或点击选择 · DOCX、PDF · 最大 200 MiB</p>
          </div>
          <AppButton :disabled="uploading || workspaceLocked" @click="chooseFile">{{ selectedFile ? '更换试卷' : '选择试卷' }}</AppButton>
        </div>
        <div v-if="isSeparate" class="import-file-picker" :class="{ 'has-file': selectedAnswerFile }" @dragover.prevent @drop.prevent="onDrop($event, true)">
          <component :is="selectedAnswerFile ? FileText : Upload" aria-hidden="true" />
          <div><strong>{{ selectedAnswerFile?.name ?? '上传参考答案' }}</strong>
            <p v-if="selectedAnswerFile">{{ formatBytes(selectedAnswerFile.size) }} · 已选择，待上传</p>
            <p v-else>拖入文件或点击选择 · DOCX、PDF · 最大 200 MiB</p>
          </div>
          <AppButton :disabled="uploading || workspaceLocked" @click="chooseAnswerFile">{{ selectedAnswerFile ? '更换答案' : '选择答案' }}</AppButton>
        </div>
      </div>
      <p v-if="source" class="import-source__current" aria-label="当前试卷来源">
        当前来源：{{ source.safe_filename }}<template v-if="source.answer_filename"> · {{ source.answer_filename }}</template>
        · {{ source.questions.length }} 题 · 已对应答案 {{ sourceAnsweredCount }} 题
      </p>
      <p class="import-inline-note"><Info aria-hidden="true" />仅有答案、没有题干的文件，请选择“分两个文件”并同时上传试卷。</p>
      <FeedbackBanner v-if="errorMessage" role="alert" tone="error" :description="errorMessage" />
      <footer class="import-actions-bar">
        <p>{{ uploading ? '正在接收文件并拆题，请保持页面打开…' : '这一步读取文件，不启动 AI 分析。' }}</p>
        <div>
          <AppButton v-if="replacing" variant="ghost" :disabled="uploading" @click="cancelReplace">取消</AppButton>
          <AppButton v-if="selectedFile || selectedAnswerFile" variant="ghost" :disabled="uploading" @click="clearFile">清除选择</AppButton>
          <AppButton v-if="!source" :disabled="uploading" @click="emit('back')">返回</AppButton>
          <AppButton type="submit" variant="primary" :loading="uploading" :disabled="submitDisabled">{{ errorMessage ? '重新上传并拆题' : '上传并拆题' }}</AppButton>
        </div>
      </footer>
      </template>
    </form>
    <div v-else class="config-source__compact">
      <span
        v-if="source"
        class="config-source__summary"
        aria-label="当前试卷来源"
        :title="source.answer_filename ? `${source.safe_filename} · ${source.answer_filename}` : source.safe_filename"
      ><template v-if="source.answer_filename">试卷 {{ source.safe_filename }} · 答案 {{ source.answer_filename }} · {{ source.questions.length }} 题 · 配上答案 {{ sourceAnsweredCount }} 题</template><template v-else>{{ source.safe_filename }} · {{ formatBytes(source.size_bytes) }} · {{ source.questions.length }} 题</template></span>
      <form class="config-source__form" @submit.prevent="submit">
        <div class="config-source__picker">
          <div class="app-segmented config-source__mode" role="group" aria-label="试卷和答案的文件形式">
            <button
              type="button"
              :class="{ 'is-active': uploadMode === 'combined' }"
              :aria-pressed="uploadMode === 'combined'"
              :disabled="uploading || workspaceLocked"
              @click="setUploadMode('combined')"
            >试卷和答案在一个文件</button>
            <button
              type="button"
              :class="{ 'is-active': uploadMode === 'separate' }"
              :aria-pressed="uploadMode === 'separate'"
              :disabled="uploading || workspaceLocked"
              @click="setUploadMode('separate')"
            >试卷、答案分两个文件</button>
          </div>
          <span id="config-source-file-label" class="sr-only">{{ isSeparate ? '选择试卷 DOCX 或 PDF' : '选择 DOCX 或 PDF' }}</span>
          <input
            ref="fileInput"
            class="config-source__native-input"
            type="file"
            :accept="fileAccept"
            aria-labelledby="config-source-file-label"
            :disabled="uploading || workspaceLocked"
            @change="onFileChange"
          >
          <span id="config-source-answer-label" class="sr-only">选择答案 DOCX 或 PDF</span>
          <input
            ref="answerInput"
            class="config-source__native-input"
            type="file"
            :accept="fileAccept"
            aria-labelledby="config-source-answer-label"
            :disabled="uploading || workspaceLocked"
            @change="onAnswerFileChange"
          >
          <div class="config-source__file-control">
            <button
              type="button"
              class="config-source__choose"
              :disabled="uploading || workspaceLocked"
              @click="chooseFile"
            >{{ source ? '更换试卷' : (isSeparate ? '选择试卷' : '选择试卷') }}</button>
            <template v-if="selectedFile !== null">
              <span
                class="config-source__file-name has-file"
                :title="selectedFile.name"
              >{{ selectedFileDescription }}</span>
              <template v-if="!isSeparate">
                <button
                  type="submit"
                  class="config-source__submit"
                  :disabled="submitDisabled"
                >上传并拆题</button>
                <button
                  type="button"
                  class="config-source__cancel"
                  :disabled="uploading"
                  @click="clearFile"
                >取消</button>
              </template>
            </template>
          </div>
          <div v-if="isSeparate" class="config-source__file-control">
            <button
              type="button"
              class="config-source__choose"
              :disabled="uploading || workspaceLocked"
              @click="chooseAnswerFile"
            >选择答案</button>
            <span
              class="config-source__file-name"
              :class="{ 'has-file': selectedAnswerFile !== null }"
              :title="selectedAnswerFile?.name"
            >{{ selectedAnswerFileDescription }}</span>
            <button
              type="submit"
              class="config-source__submit"
              :disabled="submitDisabled"
            >上传并拆题</button>
            <button
              type="button"
              class="config-source__cancel"
              :disabled="uploading"
              @click="clearFile"
            >取消</button>
          </div>
        </div>
      </form>
    </div>

    <div v-if="uploading && !importLayout" class="config-source__progress" role="status" aria-live="polite">
      <progress aria-label="上传并拆题进度" />
      <span>正在上传并拆题，请保持页面打开…</span>
    </div>
    <p v-if="errorMessage && !importLayout" class="config-source__error" role="alert">{{ errorMessage }}</p>

    <p v-if="source && source.questions.length === 0" class="config-source__empty" role="status">
      未识别到题目。当前来源已接收，可以选择更换文件。
    </p>
  </section>
</template>
