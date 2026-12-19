<script setup lang="ts">
import { computed, watch } from 'vue'
import { Lightbulb } from '@lucide/vue'
import type { Finding } from '../../api/overview-findings'
import { stepExplanation } from '../../utils/grading-reasons'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { comparisonFor } from './finding-comparison'

const props = defineProps<{ fact: Finding }>()
const expanded = defineModel<boolean>('expanded', { default: false })
watch(() => props.fact, () => { expanded.value = false })
const comparison = computed(() => comparisonFor(props.fact))
const step = computed(() => comparison.value?.step)
const note = computed(() => {
  const { note, kind, title, goal, ink } = props.fact
  const text = stepExplanation(note)
  if (goal && text.replace(/^卷面依据未达到本步要求[：:]\s*/, '') === goal) return ''
  return [kind, title, goal, ink].includes(text) ? '' : text
})

// 已核对的简单算式直接排版，正文中的其他公式仍由通用题面组件处理。
function formula(value: string) {
  return value.replace(/-/g, '−').replace(/([=<>≤≥])/g, ' $1 ')
    .replace(/([a-zA-Z0-9)])([+−])/g, '$1 $2 ')
}
</script>

<template>
  <div class="comparison">
    <template v-if="step">
      <div class="derivation">
        <b v-if="!step.before">本步正确写法</b>
        <span v-if="step.before" class="formula">{{ formula(step.before) }}</span>
        <span v-if="step.before" class="arrow">⟶</span>
        <span class="formula">{{ formula(step.after) }}</span>
      </div>
      <div class="correction">
        <b>{{ step.excerpt ? '误写为' : '作答' }}</b>
        <span class="formula">{{ formula(step.prefix) }}<mark>{{ formula(step.wrong) }}</mark>{{ formula(step.suffix) }}</span>
        <span>应为</span><span class="formula">{{ formula(step.expected) }}</span>
        <span v-if="step.rule">{{ step.rule }}</span>
      </div>
    </template>
    <template v-else-if="comparison?.missing">
      <div class="notice"><b>完整解</b><QuestionHtmlBlock :text="fact.refs[0]" typeset-text wrap /></div>
      <div class="correction"><b>漏写</b><mark>{{ comparison.missing }}</mark></div>
    </template>
    <template v-else>
      <div v-if="fact.ink" class="notice"><b>作答记录</b><QuestionHtmlBlock :text="fact.ink" typeset-text wrap /></div>
      <div v-else class="notice">没有保存这一步的作答文字。</div>
      <div v-if="note" class="notice">
        <Lightbulb :size="16" /><b>扣分说明</b><QuestionHtmlBlock :text="note" typeset-text wrap />
      </div>
      <div v-if="fact.goal" class="notice"><b>本步要求</b><QuestionHtmlBlock :text="fact.goal" typeset-text wrap /></div>
    </template>
    <details v-if="fact.refs.length" :open="expanded" @toggle="expanded = ($event.target as HTMLDetailsElement).open">
      <summary>{{ comparison ? '查看作答记录与评分依据' : '查看本步评分依据（未定位到具体错处）' }}</summary>
      <template v-if="comparison && expanded">
        <div class="notice"><b>作答记录</b><QuestionHtmlBlock :text="fact.ink" typeset-text wrap /></div>
        <div v-if="note" class="notice"><b>扣分说明</b><QuestionHtmlBlock :text="note" typeset-text wrap /></div>
        <div v-if="fact.goal" class="notice"><b>本步要求</b><QuestionHtmlBlock :text="fact.goal" typeset-text wrap /></div>
      </template>
      <div v-if="expanded" class="notice">
        <b>评分参考</b>
        <div><QuestionHtmlBlock v-for="(part, i) in fact.refs" :key="i" :text="part" typeset-text wrap /></div>
      </div>
    </details>
    <div v-if="$slots.default" class="notice bottom"><slot /></div>
  </div>
</template>

<style scoped>
.comparison { min-width: 0; font-size: var(--font-size-body); }
.derivation, .correction, .notice {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-2);
  padding: var(--space-2) var(--space-3); color: var(--color-text-secondary); font-size: var(--font-size-caption);
}
.derivation { align-items: center; background: var(--color-bg-subtle); border-radius: var(--radius-control); gap: var(--space-3); }
.arrow { font-size: 1.35rem; }
.formula { font: 1.12rem/1.5 "Cambria Math", "Times New Roman", serif; color: var(--color-text-primary); overflow-wrap: anywhere; }
.derivation .formula { font-size: 1.28rem; }
mark { color: var(--color-danger); background: transparent; font-weight: var(--font-weight-semibold); }
details { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
summary { width: fit-content; cursor: pointer; padding: var(--space-1) var(--space-3); }
.notice { flex-wrap: nowrap; border-top: 1px solid var(--color-border-subtle); }
.notice svg { flex: none; align-self: flex-start; margin-top: 2px; color: var(--color-accent); }
.notice b { white-space: nowrap; }
.notice > div, .notice :deep(.question-html) { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.bottom { justify-content: flex-end; }
</style>
