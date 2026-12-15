<script setup lang="ts">
import { computed } from 'vue'
import { CircleCheck, CircleX, Lightbulb } from '@lucide/vue'
import type { Finding } from '../../api/overview-findings'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'

const props = defineProps<{ fact: Finding }>()
// 只标出能逐对核对、恰好少一组的正整数枚举，不对代数式或解法做文本差分。
const highlight = computed(() => {
  const { ink, refs, kind } = props.fact
  if (!ink || refs.length !== 1 || kind !== '漏分类讨论/漏解') return null
  const answer = refs[0]!
  const pairs = [...answer.matchAll(/[（(]\s*(\d+)\s*[,，]\s*(\d+)\s*[)）]/g)]
  if (pairs.length < 3 || /[\\$]/.test(answer)) return null
  const text = ink.replace(/[①②③④⑤⑥⑦⑧⑨⑩\s]/g, '')
  if (/[.\-−/＋+×÷<>]/.test(text)) return null
  const numbers = text.match(/\d+/g) ?? []
  if (numbers.length !== 2 * (pairs.length - 1)) return null
  const actual = new Set<string>()
  for (let i = 0; i < numbers.length; i += 2) actual.add(numbers[i] + ',' + numbers[i + 1])
  const missing = pairs.filter(p => !actual.has(p[1] + ',' + p[2]))
  if (missing.length !== 1 || actual.size !== pairs.length - 1 || new Set(pairs.map(p => p[1] + ',' + p[2])).size !== pairs.length) return null
  const match = missing[0]!
  return { prefix: answer.slice(0, match.index), text: match[0], suffix: answer.slice(match.index + match[0].length) }
})
</script>

<template>
  <div class="comparison">
    <div v-if="fact.ink" class="sides">
      <div class="answer">
        <strong><CircleX :size="15" />作答示例</strong>
        <QuestionHtmlBlock :text="fact.ink" typeset-text wrap />
      </div>
      <div v-if="fact.refs.length" class="reference">
        <strong><CircleCheck :size="15" />本步参考写法</strong>
        <div v-if="highlight">{{ highlight.prefix }}<mark>{{ highlight.text }}</mark>{{ highlight.suffix }}</div>
        <template v-else>
          <QuestionHtmlBlock v-for="(part, i) in fact.refs" :key="i" :text="part" typeset-text wrap />
        </template>
      </div>
    </div>
    <div v-if="!fact.ink || !fact.refs.length" class="notice">{{ !fact.ink ? '没有保存这一步的作答文字。' : '没有可核对的本步参考写法。' }}</div>
    <div v-if="fact.note && fact.note !== fact.kind && fact.note !== fact.title" class="notice">
      <Lightbulb :size="16" /><b>扣分说明</b>
      <QuestionHtmlBlock :text="fact.note" typeset-text wrap />
    </div>
    <div v-if="fact.goal || $slots.default" class="notice bottom">
      <div v-if="fact.goal"><span>本步要求　</span><QuestionHtmlBlock inline :text="fact.goal" typeset-text wrap /></div>
      <slot />
    </div>
  </div>
</template>

<style scoped>
.comparison { container-type: inline-size; font-size: var(--font-size-body); }
.sides { display: grid; grid-auto-columns: minmax(0, 1fr); grid-auto-flow: column; }
.answer, .reference { padding: var(--space-3) var(--space-4); min-width: 0; overflow-wrap: anywhere; white-space: pre-line; }
.answer { --tone: var(--color-danger); }
.reference { --tone: var(--color-success); border-left: 1px solid var(--color-border-subtle); }
.sides > div { background: color-mix(in srgb, var(--tone) 4%, var(--color-bg-surface)); }
strong, .notice { display: flex; align-items: center; gap: var(--space-1); font-size: var(--font-size-caption); }
strong { color: var(--tone); margin-bottom: var(--space-1); }
mark { background: var(--color-success-subtle); color: var(--color-teacher); padding-inline: var(--space-1); font-weight: var(--font-weight-semibold); border-radius: var(--radius-control); }
.notice { color: var(--color-text-secondary); padding: var(--space-2) var(--space-3); border-top: 1px solid var(--color-border-subtle); align-items: baseline; gap: var(--space-2); }
.notice svg { flex: none; align-self: flex-start; margin-top: 2px; color: var(--color-accent); }
.notice b { white-space: nowrap; }
.notice > div, .notice :deep(.question-html) { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.bottom { align-items: center; justify-content: space-between; flex-wrap: wrap; }
.bottom > div { flex: 1 1 14rem; }
@container (max-width: 490px) {
  .sides { grid-auto-flow: row; }
  .reference { border-left: none; border-top: 1px solid var(--color-border-subtle); }
  .notice b { display: none; }
}
</style>
