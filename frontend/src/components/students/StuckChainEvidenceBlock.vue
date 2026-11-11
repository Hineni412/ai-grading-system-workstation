<script setup lang="ts">
import type { KeyStepRepeatItem } from '../../api/students'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'

const props = defineProps<{
  item: KeyStepRepeatItem
  studentName: string
}>()
const emit = defineEmits<{
  preview: [payload: { url: string; label: string }]
  question: [bankQuestionId: number]
}>()

function shortSessionName(name: string): string {
  return name.replace(/学情反馈$/, '') || name
}

function itemLabel(): string {
  return `${shortSessionName(props.item.session_name)} ${props.item.question_id.replace('(P', '(')}`
}

function openPreview(): void {
  if (props.item.evidence_url) {
    emit('preview', { url: props.item.evidence_url, label: `${props.studentName} · ${props.item.question_id}` })
  }
}
</script>

<template>
  <article class="stuck-evidence">
    <header class="stuck-evidence__head">
      <strong>{{ itemLabel() }}</strong>
      <button
        v-if="item.bank_question_id"
        type="button"
        class="stuck-evidence__original"
        :aria-label="`查看 ${item.question_id} 的题库原题`"
        @click="emit('question', item.bank_question_id)"
      >原题</button>
    </header>
    <p class="stuck-evidence__goal">步骤要求：<QuestionHtmlBlock :text="item.goal" inline typeset-text /></p>
    <p v-if="item.reason" class="stuck-evidence__reason">阅卷说明：<QuestionHtmlBlock :text="item.reason" inline typeset-text /></p>
    <button
      v-if="item.evidence_url"
      type="button"
      class="stuck-evidence__thumb"
      :aria-label="`放大查看 ${itemLabel()} 的作答图像`"
      @click="openPreview"
    >
      <img :src="item.evidence_url" :alt="`${itemLabel()} 作答图像`" loading="lazy">
    </button>
    <p v-else class="stuck-evidence__none">没有可显示的作答图像</p>
  </article>
</template>

<style scoped>
.stuck-evidence {
  display: grid;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-control);
  background: var(--color-bg-subtle);
}
.stuck-evidence__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
}
.stuck-evidence__goal,
.stuck-evidence__reason {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-dense);
}
.stuck-evidence__thumb {
  justify-self: start;
  padding: 0;
  border: 1px solid var(--color-border-default);
  border-radius: calc(var(--radius) - 2px);
  background: var(--color-bg-surface);
  cursor: zoom-in;
}
.stuck-evidence__thumb img {
  display: block;
  width: clamp(112px, 16vw, 224px);
  height: 96px;
  object-fit: contain;
}
.stuck-evidence__original {
  flex: none;
  padding: 3px 10px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  color: var(--color-accent-active);
  font-size: var(--font-size-caption);
  cursor: pointer;
}
.stuck-evidence__original:hover { border-color: var(--color-accent); background: var(--color-bg-selected); }
.stuck-evidence__none { margin: 0; color: var(--color-text-muted); font-size: var(--font-size-dense); }
</style>
