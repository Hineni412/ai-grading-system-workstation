<script setup lang="ts">
import { ref, watch } from 'vue'

import {
  knowledgeLeafLabel,
  questionBankApi,
  type QuestionBankListItem,
  type SimilarityReason,
  type SimilarityReasonKind,
  type SimilarQuestionItem,
} from '../../api/question-bank'
import { useAssemblyStore } from '../../stores/assembly'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import StatePanel from '../design-system/StatePanel.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import { useQuestionCardActions } from './useQuestionCardActions'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{
  source: QuestionBankListItem | null
}>()

const emit = defineEmits<{
  close: []
}>()

const assembly = useAssemblyStore()
const { loadAnswer, isInBasket, toggleBasket } = useQuestionCardActions()
const items = ref<SimilarQuestionItem[]>([])
const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
let requestToken = 0

async function load(question: QuestionBankListItem): Promise<void> {
  const token = ++requestToken
  items.value = []
  state.value = 'loading'
  try {
    const result = await questionBankApi.listSimilar(question.id)
    if (token !== requestToken) return
    items.value = result.items
    state.value = 'ready'
  } catch {
    if (token === requestToken) state.value = 'error'
  }
}

watch(() => props.source, question => {
  if (question) {
    void load(question)
  } else {
    requestToken += 1
    items.value = []
    state.value = 'idle'
  }
}, { immediate: true })

function retry(): void {
  if (props.source) void load(props.source)
}

// 标签类维度显示维度名 + 叶子名；信号类维度 values 已是完整短语。
const SIMILAR_REASON_KIND_LABELS: Partial<Record<SimilarityReasonKind, string>> = {
  type: '同题型',
  knowledge_point: '同知识点',
  skill: '同关键步骤',
  method: '同解法',
  model: '同模型',
}

function similarReasonKindLabel(kind: SimilarityReasonKind): string {
  return SIMILAR_REASON_KIND_LABELS[kind] ?? ''
}

function similarReasonText(reason: SimilarityReason): string {
  const values =
    reason.kind === 'type' || reason.kind === 'knowledge_point' || reason.kind === 'skill'
      ? reason.values.map(
          (value) => knowledgeLeafLabel(value).replace(/^技能[·：:]\s*/, ''),
        )
      : reason.values
  return values.join('、')
}

function similarReasonTitle(reason: SimilarityReason): string | undefined {
  return reason.kind === 'type' || reason.kind === 'knowledge_point' || reason.kind === 'skill'
    ? reason.values.join('、')
    : undefined
}
</script>

<template>
  <Sheet :open="Boolean(source)" @update:open="(value: boolean) => { if (!value) emit('close') }">
    <SheetContent class="qb-similar-drawer gap-0" :aria-describedby="undefined">
      <template v-if="source">
        <SheetHeader class="qb-similar-head">
          <SheetTitle as="h2">相似题推荐</SheetTitle>
          <p v-if="state === 'ready'">共 {{ items.length }} 道相似题</p>
        </SheetHeader>
        <FeedbackBanner v-if="assembly.message" tone="warning" :description="assembly.message" />
        <p v-else-if="assembly.saveState === 'saving'" role="status" class="qb-help">正在保存组卷篮…</p>

        <div class="qb-similar-compare">
        <section class="qb-similar-source question-reading" aria-label="原题">
          <header class="question-heading">
            <strong class="question-number">原题 · 第 {{ source.question_number || source.id }} 题</strong>
            <span class="question-meta">{{ source.question_type }}　难度 {{ source.difficulty ?? '待定' }}</span>
          </header>
          <p class="question-meta">{{ source.paper_title || '未命名试卷' }}</p>
          <QuestionContentRenderer :key="source.id" :blocks="source.rich_content?.question_blocks" :fallback="source.question_text" image-alt="原题配图" />
          <div class="question-heading">
            <QuestionAnswerPreview :key="source.id" caption="答案" :title="`原题 · 第 ${source.question_number || source.id} 题`" :load-question="signal => loadAnswer(source!.id, signal)" />
            <QuestionBasketButton size="small" :caption="isInBasket(source.id) ? '已入篮' : '入篮'" :pressed="isInBasket(source.id)" @click="toggleBasket(source.id)" />
          </div>
        </section>
        <StatePanel v-if="state === 'loading'" kind="loading" title="正在查找相似题…" />
        <StatePanel v-else-if="state === 'error'" kind="error" title="相似题暂时无法读取。" retry-label="重新查找" @retry="retry" />
        <StatePanel v-else-if="items.length === 0" kind="empty" title="当前题库中没有找到足够相似的题目。" />
        <div v-else class="qb-similar-list">
          <article v-for="item in items" :key="item.id" class="qb-similar-card question-surface">
            <header class="question-heading">
              <strong class="question-number">第 {{ item.question_number || item.id }} 题</strong>
              <span class="question-meta">{{ item.question_type }}　难度 {{ item.difficulty ?? '待定' }}</span>
            </header>
            <div class="qb-similar-card__score">
              <strong title="用于排列当前相似题，不代表题目相同的概率">推荐分 {{ Math.round(item.similarity_score * 100) }}</strong>
              <ul v-if="item.similarity_reasons.length" class="qb-similar-reasons">
                <li
                  v-for="(reason, index) in item.similarity_reasons"
                  :key="`${reason.kind}:${index}`"
                  class="qb-similar-reason"
                  :class="`is-${reason.kind}`"
                  :title="similarReasonTitle(reason)"
                >
                  <span
                    v-if="similarReasonKindLabel(reason.kind)"
                    class="qb-similar-reason__kind"
                  >{{ similarReasonKindLabel(reason.kind) }}</span>
                  <span class="qb-similar-reason__values">{{ similarReasonText(reason) }}</span>
                </li>
              </ul>
              <span v-else class="qb-similar-reasons__empty">内容相近</span>
            </div>
            <QuestionContentRenderer
              :blocks="item.rich_content?.question_blocks"
              :fallback="item.question_text"
              image-alt="相似题配图"
            />
            <footer>
              <span>{{ item.paper_title || '未命名试卷' }}</span>
              <QuestionAnswerPreview caption="答案" :title="`第 ${item.question_number || item.id} 题`" :load-question="signal => loadAnswer(item.id, signal)" />
              <QuestionBasketButton variant="secondary" size="small" :caption="isInBasket(item.id) ? '已入篮' : '入篮'" :pressed="isInBasket(item.id)" :disabled="assembly.loadState === 'error' || assembly.loadState === 'loading'" @click="toggleBasket(item.id)" />
            </footer>
          </article>
        </div>
        </div>
      </template>
    </SheetContent>
  </Sheet>
</template>
