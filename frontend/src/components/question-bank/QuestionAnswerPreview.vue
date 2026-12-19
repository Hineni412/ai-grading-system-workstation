<script setup lang="ts">
import { BookOpen } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, shallowRef, useSlots, watch } from 'vue'
import type { QuestionBankRichBlock, QuestionSolutionEvidenceResponse } from '../../api/question-bank'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'
import { moveChoice } from './question-navigation'

interface PreviewQuestion {
  question_text?: string | null
  answer_text?: string | null
  rich_content?: { question_blocks?: QuestionBankRichBlock[]; answer_blocks?: QuestionBankRichBlock[] } | null
}

interface PreviewContent {
  question: PreviewQuestion
  evidence?: QuestionSolutionEvidenceResponse | null
}

const props = withDefaults(defineProps<{
  title: string
  label?: string
  caption?: string
  stemLabel?: string
  size?: 'default' | 'small' | 'compact'
  question?: PreviewQuestion | null
  evidence?: QuestionSolutionEvidenceResponse | null
  loadQuestion?: (signal: AbortSignal) => Promise<PreviewContent>
}>(), { label: '答案与解析', size: 'small', stemLabel: '完整题面' })

const slots = useSlots()
const open = ref(false)
const present = ref(false)
const part = ref<'answer' | 'stem'>('answer')
const trigger = ref<InstanceType<typeof AppIconButton> | null>(null)
const content = shallowRef<PreviewContent | null>(null)
const loadState = ref<'idle' | 'loading' | 'error'>('idle')
let request: AbortController | null = null
const previewQuestion = computed(() => content.value?.question ?? props.question)
const hasStem = computed(() => Boolean(slots.stem || previewQuestion.value?.question_text || previewQuestion.value?.rich_content?.question_blocks?.length))
const answerBlocks = computed(() => previewQuestion.value?.rich_content?.answer_blocks)
const answerText = computed(() => previewQuestion.value?.answer_text?.trim())
const referenceAnswer = computed(() => {
  const evidence = content.value?.evidence ?? props.evidence
  if (answerText.value || answerBlocks.value?.length || !evidence?.available || !evidence.evidence) return ''
  const parts = evidence.evidence.parts
  return parts.map(part => {
    const answer = (part.response_mode === 'exact_objective' ? part.canonical_answer : part.full_answer).trim()
    return answer && parts.length > 1 ? `${part.label || part.part_id}\n${answer}` : answer
  }).filter(Boolean).join('\n\n')
})

async function load() {
  const loader = props.loadQuestion
  if (!loader) return
  request?.abort()
  request = new AbortController()
  const { signal } = request
  loadState.value = 'loading'
  try {
    const result = await loader(signal)
    if (signal.aborted) return
    content.value = result
    loadState.value = 'idle'
  } catch {
    if (!signal.aborted) loadState.value = 'error'
  }
}

watch(open, (visible) => {
  if (visible) {
    void load()
    return
  }
  request?.abort()
  request = null
})
onBeforeUnmount(() => request?.abort())

function show() {
  part.value = 'answer'
  present.value = true
  open.value = true
}
function restoreFocus(event: Event) {
  event.preventDefault()
  if (open.value) return
  present.value = false
  content.value = null
  loadState.value = 'idle'
  trigger.value?.$el.focus({ preventScroll: true })
}
defineExpose({ show })
</script>

<template>
  <AppIconButton
    ref="trigger"
    :caption="caption"
    :variant="caption ? 'secondary' : 'ghost'"
    :label="label === '答案与解析' ? '查看答案与解析' : label"
    :icon="BookOpen"
    :size="size"
    aria-haspopup="dialog"
    @click="show"
  />
  <AppDialog v-if="present" :open="open" :title="title" width="wide" class="question-answer-dialog"
    @keydown.stop @keydown.esc.prevent="open = false" @update:open="open = $event" @close-auto-focus="restoreFocus">
    <template v-if="hasStem" #header-extra>
      <div class="app-segmented" role="group" aria-label="预览内容" @keydown="moveChoice($event, 'horizontal')">
        <button type="button" :aria-pressed="part === 'answer'" @click="part = 'answer'">答案与解析</button>
        <button type="button" :aria-pressed="part === 'stem'" @click="part = 'stem'">{{ stemLabel }}</button>
      </div>
    </template>
    <div :key="part" class="question-answer-page fx-enter" role="region" :aria-label="part === 'answer' ? label : stemLabel" tabindex="0">
      <StatePanel v-if="loadState === 'loading'" kind="loading" title="正在读取答案与解析…" />
      <StatePanel v-else-if="loadState === 'error'" kind="error" title="答案与解析暂时无法读取。" retry-label="重试" @retry="load" />
      <template v-else-if="part === 'answer'">
        <p v-if="referenceAnswer" class="qb-help">原卷未附独立答案，以下显示已保存判定资料中的参考答案。</p>
        <slot name="notice" />
        <slot>
          <StatePanel v-if="!answerBlocks?.length && !answerText && !referenceAnswer" compact kind="empty" title="暂未录入答案或解析">
            <template v-if="hasStem" #actions><AppButton size="small" variant="secondary" @click="part = 'stem'">查看{{ stemLabel }}</AppButton></template>
          </StatePanel>
          <QuestionContentRenderer v-else :blocks="answerBlocks" :fallback="answerText || referenceAnswer"
            empty-label="暂未录入答案或解析" image-alt="答案配图" typeset-text />
        </slot>
      </template>
      <slot v-else name="stem">
        <QuestionContentRenderer :blocks="previewQuestion?.rich_content?.question_blocks" :fallback="previewQuestion?.question_text"
          empty-label="暂未录入题面" image-alt="题目配图" typeset-text />
      </slot>
    </div>
  </AppDialog>
</template>

<style>
.app-dialog-overlay:has(+ .question-answer-dialog) { z-index: var(--layer-answer-mask); }
.app-dialog.app-dialog--wide.question-answer-dialog {
  width: min(1120px, 92vw);
  max-height: 86dvh;
  z-index: var(--layer-answer);
}
.question-answer-dialog .app-dialog__body { display: flex; overflow: hidden; padding: 0; }
.question-answer-page { width: 100%; overflow: auto; overscroll-behavior: contain; padding: var(--space-3) var(--space-4); }
</style>
