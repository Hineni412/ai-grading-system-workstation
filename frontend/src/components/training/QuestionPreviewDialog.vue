<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { moveNavigationFocus } from '../../lib/navigation-focus'

import { questionBankApi, type QuestionBankDetail } from '../../api/question-bank'
import { ApiError } from '../../api/errors'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'

const props = defineProps<{
  questionId: number | null
  title?: string
}>()
const emit = defineEmits<{ close: [] }>()

type PanelState = 'idle' | 'loading' | 'ready' | 'error' | 'missing'

const detail = shallowRef<QuestionBankDetail | null>(null)
const panelState = ref<PanelState>('idle')
const part = ref<'stem' | 'answer'>('stem')
const reader = ref<HTMLElement | null>(null)
const positions = { stem: 0, answer: 0 }
let controller: AbortController | null = null
let trigger: HTMLElement | null = null

async function load(questionId: number): Promise<void> {
  controller?.abort()
  const active = new AbortController()
  controller = active
  detail.value = null
  panelState.value = 'loading'
  try {
    const loaded = await questionBankApi.getQuestion(questionId, active.signal)
    if (active.signal.aborted) return
    detail.value = loaded
    panelState.value = 'ready'
  } catch (error) {
    if (active.signal.aborted) return
    panelState.value = error instanceof ApiError && error.status === 404
      ? 'missing'
      : 'error'
  } finally {
    if (controller === active) controller = null
  }
}

watch(
  () => props.questionId,
  (questionId) => {
    controller?.abort()
    controller = null
    if (questionId === null) {
      detail.value = null
      panelState.value = 'idle'
      return
    }
    part.value = 'stem'
    positions.stem = positions.answer = 0
    void load(questionId)
  },
  { immediate: true },
)

onBeforeUnmount(() => controller?.abort())
watch(part, (part, previous) => {
  positions[previous] = reader.value?.scrollTop ?? 0
  void nextTick(() => { if (reader.value) reader.value.scrollTop = positions[part] })
})

function retry(): void {
  if (props.questionId !== null) void load(props.questionId)
}

function focusReader(event: Event): void {
  const active = document.activeElement
  trigger = active instanceof HTMLElement ? active : null
  if (!reader.value) return
  event.preventDefault()
  reader.value.focus({ preventScroll: true })
}

function restoreFocus(event: Event): void {
  if (trigger?.isConnected) {
    event.preventDefault()
    trigger.focus({ preventScroll: true })
  }
  trigger = null
}
</script>

<template>
  <AppDialog
    :open="questionId !== null"
    :title="title || '题目预览'"
    width="wide"
    class="question-preview-dialog"
    @update:open="open => { if (!open) emit('close') }"
    @open-auto-focus="focusReader"
    @close-auto-focus="restoreFocus"
  >
    <template v-if="detail" #header-extra>
      <div class="app-segmented question-preview__tabs" role="group" aria-label="预览内容" @keydown="moveNavigationFocus($event, 'button')">
        <button type="button" :aria-pressed="part === 'stem'" @click="part = 'stem'">题目</button>
        <button type="button" :aria-pressed="part === 'answer'" @click="part = 'answer'">答案与解析</button>
      </div>
    </template>
    <div ref="reader" class="question-preview__reader" role="region" aria-label="预览正文" tabindex="0">
      <StatePanel v-if="panelState === 'loading'" kind="loading" title="正在打开题库题目…" />
      <StatePanel v-else-if="panelState === 'missing'" kind="empty" title="该题已不在题库中" />
      <StatePanel
        v-else-if="panelState === 'error'"
        kind="error"
        title="题目暂时无法读取"
        retry-label="重新加载"
        @retry="retry"
      />
      <template v-else-if="detail">
        <p v-if="detail.paper_title || detail.question_number" class="question-preview__source">
          <span v-if="detail.paper_title">{{ detail.paper_title }}</span>
          <span v-if="detail.question_number">{{ detail.paper_title ? ' · ' : '' }}原卷第 {{ detail.question_number }} 题</span>
        </p>
        <QuestionContentRenderer
          v-if="part === 'stem'"
          :blocks="detail.rich_content.question_blocks"
          :fallback="detail.question_text"
          image-alt="题目配图"
          fallback-tables
        />
        <QuestionContentRenderer
          v-else
          :blocks="detail.rich_content.answer_blocks"
          :fallback="detail.answer_text"
          image-alt="答案配图"
          empty-label="暂未录入答案或解析"
          fallback-tables
        />
      </template>
    </div>
  </AppDialog>
</template>

<style>
.app-dialog.app-dialog--wide.question-preview-dialog {
  width: min(1000px, calc(100vw - 2 * var(--space-6)));
  max-height: calc(100dvh - 2 * var(--space-6));
}

.question-preview-dialog .app-dialog__header {
  padding-inline: var(--space-6);
}

.question-preview-dialog .app-dialog__body {
  display: flex;
  overflow: hidden;
  padding: 0;
}

.question-preview__tabs {
  flex: none;
}

.question-preview__reader {
  width: 100%;
  min-width: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: var(--space-4) var(--space-6) var(--space-6);
}

.question-preview__reader:focus-visible {
  outline-offset: calc(-1 * var(--space-1));
}

.question-preview__source {
  margin: 0 0 var(--space-4);
  padding-bottom: var(--space-3);
  border-bottom: 1px solid var(--color-border-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--line-height-body);
  overflow-wrap: anywhere;
}
</style>
