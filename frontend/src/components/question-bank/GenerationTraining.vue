<script setup lang="ts">
import type { GenerationTraining } from '../../api/question-bank'
import StatusBadge from '../design-system/StatusBadge.vue'
import QuestionHtmlBlock from './QuestionHtmlBlock.vue'

defineProps<{ notes: GenerationTraining }>()
</script>

<template>
  <div class="generation-training" role="group" aria-label="变式训练标注">
    <div class="training-title">
      <strong>训练目标</strong>
      <StatusBadge tone="ai" label="AI 标注" />
    </div>
    <QuestionHtmlBlock :text="notes.training_goal" wrap typeset-text />
    <template v-if="notes.distractors.length">
      <div class="training-title">
        <strong>干扰项设计</strong>
        <small>选错的可能原因</small>
      </div>
      <div v-for="item in notes.distractors" :key="item.label" class="training-row">
        <b>{{ item.label }}</b>
        <QuestionHtmlBlock :text="item.reason" wrap typeset-text />
      </div>
    </template>
    <div class="training-title"><strong>掌握判据</strong></div>
    <div v-for="(criterion, index) in notes.mastery_criteria" :key="index" class="training-row criterion">
      <b>{{ index + 1 }}</b>
      <QuestionHtmlBlock :text="criterion" wrap typeset-text />
    </div>
  </div>
</template>

<style scoped>
.generation-training {
  display: grid;
  gap: 7px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--color-border-subtle);
  border-radius: 10px;
  background: var(--color-bg-subtle);
  color: var(--color-text-primary);
  font-size: 14px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}
.training-title { display: flex; align-items: center; gap: 9px; }
.training-title:not(:first-child) { border-top: 1px solid var(--color-border-subtle); margin-top: 4px; padding-top: 10px; }
.training-title small { font-size: 12px; color: var(--color-text-secondary); }
.training-row { display: grid; grid-template-columns: 20px minmax(0, 1fr); gap: 8px; }
.training-row b {
  align-self: start;
  border-radius: 5px;
  line-height: 21px;
  font-size: 12px;
  text-align: center;
  color: var(--color-ai);
  background: var(--color-ai-subtle);
}
.criterion b { color: var(--color-text-secondary); background: transparent; }
</style>
