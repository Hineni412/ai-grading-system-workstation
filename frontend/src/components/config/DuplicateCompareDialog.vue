<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { computed, ref, watch } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { ArrowLeft, ArrowRight } from '@lucide/vue'

import type {
  ConfigQuestionPreview,
  ConfigSourceAsset,
  ConfigSourceDuplicateItem,
  QuestionDecision,
} from '../../api/config-workspace'
import { questionBankApi, type QuestionBankDetail } from '../../api/question-bank'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { configQuestionPreviewContent } from './config-question-materials'
import {
  configSourceDuplicateTag,
  duplicateDecisionRecorded,
  type ConfigQuestionFlag,
} from './config-question-flags'

const props = defineProps<{
  /** null = dialog closed. */
  item: ConfigSourceDuplicateItem | null
  question: ConfigQuestionPreview | null
  questionAssets: ConfigSourceAsset[]
  /** Answer-side assets are still question evidence (e.g. a figure the
      splitter attached to the answer region); shown alongside question assets. */
  answerAssets: ConfigSourceAsset[]
  decision?: QuestionDecision
  index: number
  total: number
}>()

const emit = defineEmits<{
  close: []
  prev: []
  next: []
  decide: [decision: QuestionDecision]
  reset: []
}>()

const localStem = computed(() => props.question
  ? configQuestionPreviewContent(props.question, 'question', props.questionAssets.map((asset) => asset.asset_url)) : null)
const localAnswer = computed(() => props.question
  ? configQuestionPreviewContent(props.question, 'answer', props.answerAssets.map((asset) => asset.asset_url)) : null)

const kindTag = computed<ConfigQuestionFlag | null>(() => (
  props.item ? configSourceDuplicateTag(props.item, props.decision) : null
))

const heading = computed(() => {
  const item = props.item
  if (!item) return ''
  return `《${item.matched_paper_title}》${item.matched_question_number ? `第${item.matched_question_number}题` : ''}`
})

const decided = computed(() => duplicateDecisionRecorded(props.decision))
const decidedLabel = computed(() => (decided.value ? kindTag.value?.label ?? '' : ''))

const bankDetail = ref<QuestionBankDetail | null>(null)
const bankState = ref<'idle' | 'loading' | 'ready' | 'failed'>('idle')
let bankRequest = 0

watch(() => props.item?.matched_question_id, loadBankDetail, { immediate: true })

async function loadBankDetail(questionId = props.item?.matched_question_id): Promise<void> {
  const request = ++bankRequest
  bankDetail.value = null
  if (!questionId) {
    bankState.value = 'idle'
    return
  }
  bankState.value = 'loading'
  try {
    const detail = await questionBankApi.getQuestion(questionId)
    if (request !== bankRequest) return
    bankDetail.value = detail
    bankState.value = 'ready'
  } catch {
    if (request !== bankRequest) return
    bankState.value = 'failed'
  }
}

function onKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return
  if (event.target instanceof Element && event.target.closest('input, textarea, [contenteditable]')) return
  if (event.key === 'ArrowLeft' && props.index > 0) emit('prev')
  else if (event.key === 'ArrowRight' && props.index < props.total - 1) emit('next')
  else return
  event.preventDefault()
}

function decideBankMatch(bankMatch: 'same' | 'different' | 'reanalyze'): void {
  const question = props.question
  const item = props.item
  if (!question || !item) return
  emit('decide', {
    question_id: question.question_id,
    excluded: props.decision?.excluded ?? false,
    bank_match: bankMatch,
    bank_question_id: bankMatch === 'same' ? item.matched_question_id : null,
  })
}

function decideBankAnswer(): void {
  const question = props.question
  const item = props.item
  if (!question || !item || !item.suggested_answer_override) return
  emit('decide', {
    question_id: question.question_id,
    excluded: props.decision?.excluded ?? false,
    answer_confirmed: true,
    answer_override: item.suggested_answer_override,
  })
}
</script>

<template>
  <AppDialog
    :open="item !== null"
    :title="question ? `${question.question_id} · 与题库对照` : '与题库对照'"
    class="dup-compare"
    data-testid="dup-compare-dialog"
    @update:open="!$event && emit('close')"
    @keydown="onKeydown"
  >
    <template #header-extra>
      <span
        v-if="kindTag"
        class="question-review__flag"
        :class="`question-review__flag--${kindTag.tone ?? 'warning'}`"
      >{{ kindTag.label }}</span>
      <span v-if="item" class="dup-compare__counter" role="status">{{ index + 1 }} / {{ total }}</span>
    </template>
    <template v-if="item && question">

          <p v-if="item.reason" class="dup-compare__reason">{{ item.reason }}</p>
          <div :key="question.question_id" class="dup-compare__panes">
            <section class="dup-compare__pane">
              <header class="question-heading"><strong class="question-number">本卷 · {{ question.question_id }}</strong></header>
              <QuestionContentRenderer
                :blocks="localStem?.blocks"
                :fallback="question.question_preview"
                empty-label="题目文字未提供预览。"
                :supplemental-image-urls="localStem?.supplemental"
              />
              <div
                v-if="answerAssets.length"
                class="dup-compare__assets"
              >
                <img
                  v-for="(asset, indexOf) in answerAssets"
                  :key="asset.asset_id"
                  :src="asset.asset_url"
                  :alt="`${question.question_id} 答案图 ${indexOf + 1}`"
                >
              </div>
              <QuestionAnswerPreview v-if="localAnswer?.blocks.length || question.answer_preview || answerAssets.length" caption="本卷答案"
                label="本卷答案" :title="`本卷 · ${question.question_id}`">
                <QuestionContentRenderer :blocks="localAnswer?.blocks" :fallback="question.answer_preview"
                  :supplemental-image-urls="localAnswer?.supplemental" empty-label="答案内容暂未识别。"
                  image-alt="本卷答案图" />
                <template #stem>
                  <QuestionContentRenderer :blocks="localStem?.blocks" :fallback="question.question_preview"
                    :supplemental-image-urls="localStem?.supplemental" />
                </template>
              </QuestionAnswerPreview>
            </section>

            <section class="dup-compare__pane">
              <header class="question-heading"><strong class="question-number">题库 · #{{ item.matched_question_id }}</strong> <span class="question-meta">{{ heading }}</span></header>
              <StatePanel v-if="bankState === 'loading'" kind="loading" compact title="正在读取题库题目…" />
              <StatePanel v-else-if="bankState === 'failed'" kind="error" compact title="题库题目暂时无法读取"
                retry-label="重新读取题库题目" @retry="loadBankDetail()" />
              <template v-else-if="bankDetail">
                <QuestionContentRenderer
                  :blocks="bankDetail.rich_content.question_blocks"
                  :fallback="bankDetail.question_text"
                  empty-label="题库题目暂无题干。"
                  image-alt="题目配图"
                  typeset-text
                />
                <QuestionAnswerPreview :question="bankDetail" label="题库答案" caption="题库答案" :title="`题库 · 第 ${bankDetail.question_number || bankDetail.id} 题`" />
              </template>
            </section>
          </div>

          <QuestionAnswerPreview v-if="item.kind === 'answer_conflict'" label="对照两份答案" caption="对照两份答案" :title="`${question.question_id} · 答案对照`">
            <div class="dup-compare__answers">
              <div>
                <strong>本卷答案</strong>
                <QuestionContentRenderer :blocks="localAnswer?.blocks" :fallback="question.answer_preview"
                  :supplemental-image-urls="localAnswer?.supplemental" empty-label="未识别" image-alt="本卷答案图" />
              </div>
              <div>
                <strong>题库答案</strong>
                <QuestionContentRenderer :blocks="bankDetail?.rich_content.answer_blocks"
                  :fallback="bankDetail?.answer_text || item.bank_answer_text" empty-label="未提供" image-alt="题库答案图" />
              </div>
            </div>
          </QuestionAnswerPreview>

    </template>
    <template v-if="item && question" #footer>
          <div class="dup-compare__foot">
            <div v-if="total > 1" class="dup-compare__nav">
              <AppButton size="small" :disabled="index <= 0" aria-label="上一题"
                title="上一题（左方向键）" @click="emit('prev')">
                <template #leading><ArrowLeft :size="15" /></template>上一题
              </AppButton>
              <AppButton size="small" :disabled="index >= total - 1" aria-label="下一题"
                title="下一题（右方向键）" @click="emit('next')">
                下一题<ArrowRight :size="15" aria-hidden="true" />
              </AppButton>
            </div>
            <div class="dup-compare__actions" aria-live="polite">
              <template v-if="decided">
                <span class="dup-compare__decided" data-testid="dup-compare-decided">
                  {{ decidedLabel }}
                </span>
                <AppButton size="small" @click="emit('reset')">撤销</AppButton>
              </template>
              <template v-else>
                <template v-if="item.kind === 'exact_needs_analysis'">
                  <span class="dup-compare__action-note">补做评分资料的题号在费用确认处一起核对。</span>
                </template>
                <template v-else-if="item.kind === 'image_uncertain' || item.kind === 'suspected'">
                  <AppButton @click="decideBankMatch('same')">{{ item.kind === 'image_uncertain' ? '图片一致，是同一题' : '是同一题' }}</AppButton>
                  <AppButton @click="decideBankMatch('different')">不是同一题</AppButton>
                </template>
                <template v-else-if="item.kind === 'answer_conflict'">
                  <AppButton title="保留本卷答案，按新题分析入库" @click="decideBankMatch('different')">不是同一题</AppButton>
                  <span class="dup-compare__action-note">
                    <AppButton :disabled="!item.suggested_answer_override" @click="decideBankAnswer">题库答案正确</AppButton>
                    <small>本卷将改用题库答案</small>
                  </span>
                </template>
              </template>
            </div>
          </div>
    </template>
  </AppDialog>
</template>

<style>
.dup-compare {
  width: 88vw;
  max-width: none;
  height: 88dvh;
}

.dup-compare .app-dialog__body {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  padding: var(--space-4);
}
</style>

<style scoped>
.dup-compare__reason {
  margin: 0;
  overflow-wrap: anywhere;
  max-height: 3lh;
  overflow: auto;
  color: var(--color-text-secondary);
  font-size: var(--font-size-dense);
}

.dup-compare__counter {
  flex: 0 0 auto;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-variant-numeric: tabular-nums;
}


.dup-compare__panes {
  display: grid;
  flex: 1 1 auto;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--space-3);
  min-height: 0;
  padding-block: var(--space-3);
}

.dup-compare__pane {
  min-width: 0;
  padding: var(--space-3);
  overflow: auto;
  border: var(--border-width) solid var(--color-border-subtle);
  border-radius: var(--radius-md);
  background: var(--secondary);
}

.dup-compare__pane > header {
  margin-block-end: var(--space-2);
  overflow-wrap: anywhere;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}

.dup-compare__assets {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  margin-block-start: var(--space-2);
}

.dup-compare__assets img {
  max-width: min(100%, 360px);
  max-height: min(220px, 34vh);
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-sm);
}


.dup-compare__answers {
  flex: none;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: var(--space-2);
  padding-block-end: var(--space-2);
}

.dup-compare__answers > div {
  min-width: 0;
  padding: var(--space-2);
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-sm);
}

.dup-compare__answers strong { font-size: var(--font-size-body); }
.dup-compare__answers p {
  margin: var(--space-1) 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.dup-compare__foot {
  width: 100%;
  display: flex;
  align-items: center;
  gap: var(--space-3);
  flex-wrap: wrap;
}
.dup-compare__nav,
.dup-compare__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.dup-compare__actions { margin-inline-start: auto; }
.dup-compare__action-note {
  display: inline-flex;
  align-items: center;
  gap: var(--space-2);
}

.dup-compare__action-note small {
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
}

.dup-compare__decided {
  padding: 1px var(--space-2);
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-tag);
  background: var(--secondary);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}

</style>
