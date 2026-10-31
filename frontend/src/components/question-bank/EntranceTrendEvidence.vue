<script setup lang="ts">
import { ArrowUpRight } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { questionBankApi, type QuestionBankDetail } from '../../api/question-bank'
import type { TrendCitation, TrendComparison, TrendInsight, TrendStatistics } from '../../api/entrance-trends'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import BackButton from '../design-system/BackButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{
  citation: TrendCitation | null; insight: TrendInsight | null; comparison: TrendComparison | null
  statistics: Pick<TrendStatistics, 'papers' | 'occurrences'>
}>()
const emit = defineEmits<{ close: []; back: []; citation: [value: TrendCitation] }>()
const detail = ref<QuestionBankDetail | null>(null)
const loading = ref(false)
const error = ref('')
const readerBody = ref<HTMLElement | null>(null)
const groupTitle = ref<HTMLElement | null>(null)
const questionTitle = ref<HTMLElement | null>(null)
let controller: AbortController | null = null
let groupScrollTop = 0
const papers = computed(() => [...props.statistics.papers].sort((a, b) => (a.year ?? 0) - (b.year ?? 0)))
const sources = computed(() => props.statistics.occurrences.filter(r => r.question_id === props.citation?.question_id).map(r => {
  const paper = props.statistics.papers.find(p => p.id === r.paper_id)
  return `${paper?.year ?? ''} 年 · 第 ${r.number} 题${paper?.is_recall ? ' · 回忆版' : ''}`
}))
function panel() { return readerBody.value?.closest<HTMLElement>('.entrance-trend-evidence') }
function sourceLabel(c: TrendCitation) {
  return props.statistics.occurrences.filter(r => r.question_id === c.question_id).map(r => {
    const paper = props.statistics.papers.find(p => p.id === r.paper_id)
    return `${paper?.year ?? ''} · 第 ${r.number} 题`
  }).join(' / ')
}
function citationsForPaper(id: number) {
  const ids = new Set(props.statistics.occurrences.filter(r => r.paper_id === id).map(r => r.question_id))
  return props.insight?.evidence.filter(c => ids.has(c.question_id)) ?? []
}
function openCitation(c: TrendCitation) {
  groupScrollTop = panel()?.scrollTop ?? 0
  emit('citation', c)
}
async function load() {
  controller?.abort()
  detail.value = null
  error.value = ''
  loading.value = false
  if (!props.citation) return
  const request = new AbortController()
  controller = request
  loading.value = true
  try { detail.value = await questionBankApi.getQuestion(props.citation.question_id, request.signal) }
  catch (e) { if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '原题暂时无法读取' }
  finally { if (!request.signal.aborted) loading.value = false }
}
watch(() => props.citation, (next, previous) => {
  void load()
  void nextTick(() => {
    const element = panel()
    if (element) element.scrollTop = next ? 0 : groupScrollTop
    if (next) questionTitle.value?.focus({ preventScroll: true })
    else if (previous && props.insight) groupTitle.value?.focus({ preventScroll: true })
  })
}, { immediate: true })
watch(() => props.insight, next => {
  if (!next) return
  groupScrollTop = 0
  void nextTick(() => { const element = panel(); if (element) element.scrollTop = 0 })
})
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <Sheet :open="Boolean(citation || insight)" @update:open="(value: boolean) => { if (!value) emit('close') }">
    <SheetContent class="entrance-trend-evidence" :aria-describedby="undefined">
      <SheetHeader class="entrance-trend-evidence__header"><SheetTitle as="h2">{{ citation ? '查看题目依据' : '三年依据' }}</SheetTitle></SheetHeader>
      <div ref="readerBody" class="entrance-trend-evidence__body">
        <template v-if="citation">
          <BackButton v-if="insight" label="三年依据" @click="emit('back')" />
          <h3 ref="questionTitle" class="entrance-trend-evidence__source" tabindex="-1">{{ sources.join(' / ') }}<span v-if="citation.part_id"> · {{ citation.part_id }}</span></h3>
          <section v-if="citation.quote" class="entrance-trend-evidence__quote">
            <h3>生成报告时引用的原文</h3><blockquote>{{ citation.quote }}</blockquote><p>{{ citation.explanation }}</p>
          </section>
          <p v-else class="entrance-trend-evidence__source">{{ citation.explanation }}</p>
          <h3>题库中的当前原题</h3>
          <p class="entrance-trend-evidence__note">下方为当前题面与配图，请与上方保存的引用分别核对。</p>
          <StatePanel v-if="loading" kind="loading" title="正在读取原题" />
          <StatePanel v-else-if="error" kind="error" :title="error" retry-label="重试" @retry="load" />
          <template v-else-if="detail">
            <QuestionContentRenderer :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text" media-mode="detail" />
            <details v-if="detail.answer_text || detail.rich_content.answer_blocks.length" class="entrance-trend-evidence__answer"><summary>查看答案与解析</summary><QuestionContentRenderer :blocks="detail.rich_content.answer_blocks" :fallback="detail.answer_text" media-mode="detail" /></details>
          </template>
        </template>
        <template v-else-if="insight">
          <h3 ref="groupTitle" class="entrance-trend-evidence__group-title" tabindex="-1">{{ insight.title }}</h3>
          <div class="entrance-trend-evidence__years">
            <div v-for="paper in papers" :key="paper.id" class="entrance-trend-evidence__year"><h4>{{ paper.year }}</h4><div>
              <template v-if="comparison"><template v-for="(example, i) in comparison.examples.filter(e => e.year === paper.year)" :key="i"><p>{{ example.task }}</p><button type="button" class="trend-text-button" @click="openCitation(example.citation)">{{ sourceLabel(example.citation) }} <ArrowUpRight :size="14" aria-hidden="true" /></button></template><p v-if="!comparison.examples.some(e => e.year === paper.year)" class="trend-note">暂无可比依据</p></template>
              <template v-else><button v-for="(c, i) in citationsForPaper(paper.id)" :key="i" type="button" class="trend-text-button" @click="openCitation(c)">{{ sourceLabel(c) }} <ArrowUpRight :size="14" aria-hidden="true" /></button><p v-if="!citationsForPaper(paper.id).length" class="trend-note">暂无可比依据</p></template>
            </div></div>
          </div>
          <div class="entrance-trend-evidence__interpretation"><p>{{ insight.summary }}</p><p><strong>适用边界：</strong>{{ insight.boundary }}</p></div>
          <div class="trend-citations"><button v-for="(c, i) in insight.evidence" :key="i" type="button" @click="openCitation(c)">{{ sourceLabel(c) }} <ArrowUpRight :size="14" aria-hidden="true" /></button></div>
        </template>
      </div>
    </SheetContent>
  </Sheet>
</template>

<style>
.entrance-trend-evidence { width: min(640px, 94vw) !important; max-width: none !important; overflow-y: auto; padding: 24px 28px; gap: 18px; color: var(--color-text-primary); }
.entrance-trend-evidence__header { position: sticky; top: -24px; z-index: 2; background: var(--color-bg-surface); padding: 10px 30px 16px 0; border-bottom: 1px solid var(--color-border-default); }
.entrance-trend-evidence__body { display: grid; gap: 16px; min-width: 0; }
.entrance-trend-evidence h3 { margin: 0; font-size: 16px; font-weight: 600; line-height: 1.6; }
.entrance-trend-evidence .entrance-trend-evidence__group-title { font-size: 18px; }
.entrance-trend-evidence__source { font-size: 14px; color: var(--color-text-secondary); margin: 0; }
.entrance-trend-evidence__quote { background: var(--color-accent-subtle); padding: 18px; border-radius: var(--radius-control); }
.entrance-trend-evidence__quote blockquote { margin: 12px 0; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; }
.entrance-trend-evidence__quote p { margin: 0; color: var(--color-text-secondary); font-size: 14px; line-height: 1.7; }
.entrance-trend-evidence__note { margin: 0; color: var(--color-text-secondary); font-size: 13px; line-height: 1.75; }
.entrance-trend-evidence__answer { border-top: 1px solid var(--color-border-default); padding-top: 16px; }
.entrance-trend-evidence__answer summary { cursor: pointer; color: var(--color-accent); margin-bottom: 16px; }
.entrance-trend-evidence__year { display: grid; grid-template-columns: 42px minmax(0, 1fr); gap: 12px; border-top: 1px solid var(--color-border-subtle); padding: 14px 0; }
.entrance-trend-evidence__year h4 { font-size: 14px; margin: 0; padding-top: 2px; }
.entrance-trend-evidence__year p { margin: 0 0 8px; font-size: 13px; color: var(--color-text-secondary); line-height: 1.8; }
.entrance-trend-evidence__interpretation { border-top: 1px solid var(--color-border-default); padding-top: 4px; }
.entrance-trend-evidence__interpretation p { margin: 12px 0; font-size: 13px; color: var(--color-text-secondary); line-height: 1.8; }
.entrance-trend-evidence__interpretation strong { color: var(--color-text-primary); font-weight: 600; }
</style>