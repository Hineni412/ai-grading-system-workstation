<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { questionBankApi, type QuestionBankDetail } from '../../api/question-bank'
import type { TrendCitation, TrendStatistics } from '../../api/entrance-trends'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{ citation: TrendCitation | null; statistics: Pick<TrendStatistics, 'papers' | 'occurrences'> }>()
const emit = defineEmits<{ close: [] }>()
const detail = ref<QuestionBankDetail | null>(null)
const loading = ref(false)
const error = ref('')
let controller: AbortController | null = null
const sources = computed(() => props.statistics.occurrences.filter(r => r.question_id === props.citation?.question_id).map(r => {
  const paper = props.statistics.papers.find(p => p.id === r.paper_id)
  return `${paper?.year ?? ''} 年 · 第 ${r.number} 题${paper?.is_recall ? ' · 回忆版' : ''}`
}))
async function load() {
  controller?.abort()
  detail.value = null
  error.value = ''
  if (!props.citation) return
  const request = new AbortController()
  controller = request
  loading.value = true
  try { detail.value = await questionBankApi.getQuestion(props.citation.question_id, request.signal) }
  catch (e) { if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '原题暂时无法读取' }
  finally { if (!request.signal.aborted) loading.value = false }
}
watch(() => props.citation, () => void load(), { immediate: true })
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <Sheet :open="Boolean(citation)" @update:open="(value: boolean) => { if (!value) emit('close') }">
    <SheetContent class="entrance-trend-evidence" :aria-describedby="undefined">
      <SheetHeader><SheetTitle as="h2">查看题目依据</SheetTitle></SheetHeader>
      <template v-if="citation">
        <p class="entrance-trend-evidence__source">{{ sources.join(' / ') }}<span v-if="citation.part_id"> · {{ citation.part_id }}</span></p>
        <section v-if="citation.quote" class="entrance-trend-evidence__quote">
          <h3>生成报告时引用的原文</h3><blockquote>{{ citation.quote }}</blockquote>
          <p>{{ citation.explanation }}</p>
        </section>
        <p v-else class="entrance-trend-evidence__source">{{ citation.explanation }}</p>
        <h3>题库中的当前原题</h3>
        <p class="entrance-trend-evidence__note">下方读取当前题面与配图。若后来修改过题目，请与上方保存的引用分别核对。</p>
        <StatePanel v-if="loading" kind="loading" title="正在读取原题" />
        <StatePanel v-else-if="error" kind="error" :title="error" retry-label="重试" @retry="load" />
        <template v-else-if="detail">
          <QuestionContentRenderer :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text" media-mode="detail" />
          <details v-if="detail.answer_text || detail.rich_content.answer_blocks.length" class="entrance-trend-evidence__answer">
            <summary>查看答案与解析</summary>
            <QuestionContentRenderer :blocks="detail.rich_content.answer_blocks" :fallback="detail.answer_text" media-mode="detail" />
          </details>
        </template>
      </template>
    </SheetContent>
  </Sheet>
</template>

<style>
.entrance-trend-evidence { width: min(740px, 94vw) !important; max-width: none !important; overflow-y: auto; padding: 28px; gap: 18px; color: var(--color-text-primary); }
.entrance-trend-evidence h3 { margin: 0; font-size: 16px; font-weight: 600; }
.entrance-trend-evidence__source { font-size: 14px; color: var(--color-text-secondary); margin: 0; }
.entrance-trend-evidence__quote { background: var(--color-accent-subtle); border-left: 3px solid var(--color-accent); padding: 18px; border-radius: 4px; }
.entrance-trend-evidence__quote blockquote { margin: 12px 0; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.8; }
.entrance-trend-evidence__quote p { margin: 0; color: var(--color-text-secondary); font-size: 14px; line-height: 1.7; }
.entrance-trend-evidence__note { margin: -8px 0 0; font-size: 13px; color: var(--color-text-muted); }
.entrance-trend-evidence__answer { border-top: 1px solid var(--color-border-default); padding-top: 16px; }
.entrance-trend-evidence__answer summary { cursor: pointer; color: var(--color-accent); margin-bottom: 16px; }
</style>
