<script setup lang="ts">
import { computed, ref, useSlots } from 'vue'
import type { QuestionBankRichBlock } from '../../api/question-bank'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = withDefaults(defineProps<{
  title: string
  label?: string
  question?: {
    question_text?: string | null
    answer_text?: string | null
    rich_content?: { question_blocks?: QuestionBankRichBlock[]; answer_blocks?: QuestionBankRichBlock[] } | null
  } | null
}>(), { label: '答案与解析' })

const slots = useSlots()
const hasStem = computed(() => Boolean(slots.stem || props.question?.question_text || props.question?.rich_content?.question_blocks?.length))
const open = ref(false)
const part = ref<'answer' | 'stem'>('answer')
const trigger = ref<InstanceType<typeof AppButton> | null>(null)

function show() {
  part.value = 'answer'
  open.value = true
}
function restoreFocus(event: Event) {
  event.preventDefault()
  trigger.value?.$el.focus({ preventScroll: true })
}
defineExpose({ show })
</script>

<template>
  <AppButton ref="trigger" type="button" variant="ghost" size="small" aria-haspopup="dialog" @click="show">{{ label }}</AppButton>
  <AppDialog v-if="open" :open="open" :title="title" width="wide" class="question-answer-dialog"
    @keydown.stop @keydown.esc.prevent="open = false" @update:open="open = $event" @close-auto-focus="restoreFocus">
    <template v-if="hasStem" #header-extra>
      <div class="app-segmented" role="group" aria-label="预览内容">
        <button type="button" :aria-pressed="part === 'answer'" @click="part = 'answer'">答案与解析</button>
        <button type="button" :aria-pressed="part === 'stem'" @click="part = 'stem'">完整题面</button>
      </div>
    </template>
    <div :key="part" class="question-answer-page" role="region" :aria-label="part === 'answer' ? label : '完整题面'" tabindex="0">
      <template v-if="part === 'answer'">
        <slot name="notice" />
        <slot>
          <QuestionContentRenderer :blocks="question?.rich_content?.answer_blocks" :fallback="question?.answer_text?.trim()"
            empty-label="暂未录入答案或解析" image-alt="答案配图" media-mode="detail" typeset-text />
        </slot>
      </template>
      <slot v-else name="stem">
        <QuestionContentRenderer :blocks="question?.rich_content?.question_blocks" :fallback="question?.question_text"
          empty-label="暂未录入题面" image-alt="题目配图" media-mode="detail" typeset-text />
      </slot>
    </div>
  </AppDialog>
</template>

<style>
.app-dialog-overlay:has(+ .question-answer-dialog) { z-index: 1210; }
.app-dialog.app-dialog--wide.question-answer-dialog {
  width: min(1120px, 92vw);
  max-height: 86dvh;
  z-index: 1211;
}
.question-answer-dialog .app-dialog__body { display: flex; overflow: hidden; padding: 0; }
.question-answer-page { width: 100%; overflow: auto; overscroll-behavior: contain; padding: var(--space-5) clamp(20px, 4vw, 64px); }
</style>
