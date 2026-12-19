<script setup lang="ts">
import { moveChoice } from './question-navigation'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import { computed, ref, watch } from 'vue'

import {
  questionBankApi,
  type ChapterExamCellColumn,
  type ChapterExamTypicalPick,
  type QuestionBankDetail,
  type QuestionBankListItem,
} from '../../api/question-bank'
import { useAssemblyStore } from '../../stores/assembly'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import ChapterExamStageDots from './ChapterExamStageDots.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'
import { examTargetKind, examTargetName, typicalQuestionStages, type ChapterExamTypicalCard } from './chapterExamTypical'

const props = defineProps<{
  cards: ChapterExamTypicalCard[]
  start: { cardKey: string; tier: ChapterExamCellColumn }
  items: ReadonlyMap<number, QuestionBankListItem>
}>()

const emit = defineEmits<{ close: [] }>()

const TIER_ORDER: ChapterExamCellColumn[] = ['basic', 'mid', 'hard']
const TIER_LABELS: Record<ChapterExamCellColumn, string> = { basic: '基础', mid: '中档', hard: '提高' }

const assembly = useAssemblyStore()
const initialIndex = props.cards.findIndex(row => row.cardKey === props.start.cardKey)
const index = ref(initialIndex)
const pickIndex = ref(Math.max(0, props.cards[initialIndex]?.row.typical.findIndex(row => row.tier === props.start.tier) ?? 0))
const answerPreview = ref<InstanceType<typeof QuestionAnswerPreview> | null>(null)
const detail = ref<QuestionBankDetail | null>(null)
const detailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const detailCache = new Map<number, QuestionBankDetail>()
let requestToken = 0

const card = computed(() => props.cards[index.value] ?? null)
const pick = computed<ChapterExamTypicalPick | null>(
  () => card.value?.row.typical[Math.min(pickIndex.value, (card.value?.row.typical.length ?? 1) - 1)] ?? null,
)
const summaryItem = computed(() => (pick.value ? props.items.get(pick.value.question_id) ?? null : null))
const question = computed(() => (detail.value?.id === pick.value?.question_id ? detail.value : summaryItem.value))
const inBasket = computed(() => (pick.value ? assembly.draft.basket_ids.includes(pick.value.question_id) : false))

watch(() => pick.value?.question_id, () => { void loadDetail() }, { immediate: true })

async function loadDetail(): Promise<void> {
  const token = ++requestToken
  const id = pick.value?.question_id
  if (!id) {
    detail.value = null
    detailState.value = 'idle'
    return
  }
  const cached = detailCache.get(id)
  if (cached) {
    detail.value = cached
    detailState.value = 'ready'
    return
  }
  detailState.value = 'loading'
  try {
    const value = await questionBankApi.getQuestion(id)
    detailCache.set(id, value)
    if (token !== requestToken) return
    detail.value = value
    detailState.value = 'ready'
  } catch {
    if (token === requestToken) detailState.value = 'error'
  }
}

function step(delta: number): void {
  const next = index.value + delta
  if (next < 0 || next >= props.cards.length) return
  index.value = next
  pickIndex.value = 0
}

function selectTier(tier: ChapterExamCellColumn): void {
  const found = card.value?.row.typical.findIndex(row => row.tier === tier) ?? -1
  if (found >= 0) pickIndex.value = found
}

async function toggleBasket(): Promise<void> {
  if (!pick.value) return
  const id = pick.value.question_id
  if (assembly.loadState === 'idle') await assembly.load()
  if (assembly.loadState === 'loading' || assembly.loadState === 'error' || pick.value?.question_id !== id) return
  if (inBasket.value) await assembly.removeQuestion(id)
  else await assembly.addQuestions([id])
}

function retry(): void {
  const id = pick.value?.question_id
  if (id) detailCache.delete(id)
  void loadDetail()
}

/* 点击配图或按 F，在对话框内切换放大与还原。 */
const bodyEl = ref<HTMLElement | null>(null)

function onFigureClick(event: MouseEvent): void {
  const target = event.target as HTMLElement | null
  const img = target instanceof HTMLImageElement
    ? target
    : target?.closest('.question-content__image-button')?.querySelector('img') ?? null
  if (!img || !bodyEl.value?.contains(img)) return
  event.preventDefault()
  event.stopPropagation()
  img.classList.toggle('is-zoom')
}

function toggleFirstFigure(): void {
  bodyEl.value?.querySelector<HTMLImageElement>('.question-content__media img, .question-html img')
    ?.classList.toggle('is-zoom')
}

// 快捷键在对话框内捕获；输入控件与嵌套浮层（相似题等）不触发。
function onKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return
  const target = event.target as HTMLElement | null
  if (target?.closest('input, textarea, select, [contenteditable]')) return
  const key = event.key.toLowerCase()
  if (key === 'a' || key === 'd') {
    event.preventDefault()
    step(key === 'a' ? -1 : 1)
  } else if (['1', '2', '3'].includes(key)) {
    event.preventDefault()
    selectTier(TIER_ORDER[Number(key) - 1]!)
  } else if (key === 'r') {
    event.preventDefault()
    answerPreview.value?.show()
  } else if (key === 'f') {
    event.preventDefault()
    toggleFirstFigure()
  } else if (key === 'b') {
    event.preventDefault()
    if (!event.repeat) void toggleBasket()
  }
}

function onOpenChange(open: boolean): void {
  if (!open) emit('close')
}
</script>

<template>
  <AppDialog
    :open="Boolean(card)"
    :title="card ? examTargetName(card.row) : '典型题'"
    width="wide"
    class="cep-tv-dialog"
    aria-keyshortcuts="A D 1 2 3 R B F Escape"
    @update:open="onOpenChange"
    @close-auto-focus.prevent
    @keydown="onKeydown"
  >
    <template v-if="card" #header-extra>
      <div class="cep-tv-head">
        <small class="cep-tv-meta">{{ card.sectionLabel }} · 本节第{{ card.rank }}常考 · {{ card.row.total }} 题 · {{ card.row.group_count }} 卷组</small>
        <small class="cep-tv-progress" :aria-label="`第 ${index + 1} 个${examTargetKind(card.row)}，共 ${cards.length} 个`">{{ index + 1 }} / {{ cards.length }}</small>
        <div v-if="pick" class="app-segmented cep-tier-tabs" role="group" :aria-label="`${examTargetName(card.row)}难度档`" @keydown="moveChoice($event, 'horizontal')">
          <button
            v-for="(row, rowIndex) in card.row.typical"
            :key="row.question_id"
            type="button"
            :class="`is-${row.tier}`"
            :aria-pressed="pick === row"
            @click="pickIndex = rowIndex"
          >{{ TIER_LABELS[row.tier] }}</button>
        </div>
      </div>
    </template>
    <div v-if="pick" ref="bodyEl" class="cep-tv-body" @click.capture="onFigureClick">
      <FeedbackBanner v-if="assembly.message" tone="warning" :description="assembly.message" />
      <StatePanel v-if="detailState === 'loading' && !question" kind="loading" title="正在读取题目…" />
      <StatePanel v-else-if="detailState === 'error' && !question" kind="error" title="题目暂时无法读取。" retry-label="重试" @retry="retry" />
      <QuestionContentRenderer
        v-else
        :key="pick.question_id"
        :blocks="detail?.id === pick.question_id ? detail.rich_content.question_blocks : summaryItem?.rich_content?.question_blocks"
        :fallback="question?.question_text ?? ''"
        image-alt="题目配图"
      />
    </div>
    <template v-if="card && pick" #footer>
      <span v-if="question" class="cep-tv-source">
        <ChapterExamStageDots :stages="typicalQuestionStages(card.row, pick)" source />
        {{ question.paper_title || '未命名试卷' }} · 第 {{ question.question_number || question.id }} 题
      </span>
      <div class="cep-tv-actions">
        <QuestionAnswerPreview
          v-if="detail?.id === pick.question_id"
          ref="answerPreview"
          caption="答案"
          :key="pick.question_id"
          :title="`典型题 · 第 ${detail.question_number || detail.id} 题`"
          :question="detail"
        />
        <AppButton v-else-if="question && detailState === 'error'" size="small" variant="ghost" @click="retry">重试读取答案</AppButton>
        <span v-else-if="question && detailState === 'loading'" role="status">正在读取答案…</span>
        <QuestionBasketButton size="small" variant="secondary" :caption="inBasket ? '已入篮' : '入篮'" :pressed="inBasket" @click="toggleBasket" />
      </div>
      <div class="cep-key-hints cep-tv-hint">
        <span><kbd>A</kbd> <kbd>D</kbd> 切换{{ examTargetKind(card.row) }}</span>
        <span><kbd>1–3</kbd> 切换难度</span>
        <span><kbd>R</kbd> 答案</span>
        <span><kbd>B</kbd> 组卷篮</span>
        <span><kbd>F</kbd> 缩放配图</span>
        <span><kbd>Esc</kbd> 关闭</span>
      </div>
    </template>
  </AppDialog>
</template>
