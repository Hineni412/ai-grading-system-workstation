<script setup lang="ts">
import { vContentChange } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { QuestionBankListItem } from '../../api/question-bank'
import { useAssemblyStore } from '../../stores/assembly'
import { useQuestionBankStore } from '../../stores/question-bank'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionCard from './QuestionCard.vue'
import QuestionRestoreNotice from './QuestionRestoreNotice.vue'
import QuestionSimilarSheet from './QuestionSimilarSheet.vue'

const props = withDefaults(defineProps<{
  paperMode?: boolean
  firstScreen?: boolean
  selectionInTray?: boolean
  retryList?: () => void
  showRestore?: boolean
  questionLabels?: Record<number, string>
}>(), {
  paperMode: false,
  questionLabels: undefined,
})

const store = useQuestionBankStore()
const ledger = ref<HTMLElement | null>(null)
// 首次按标签进入时只先创建可见题卡。勾选、总数、翻页始终使用完整题单；
// 返回旧位置或指定题目时一次挂载，供定位与焦点恢复使用。
const firstScreenOnly = ref(Boolean(props.firstScreen && !store.selectedQuestionId))
const screenRows = Math.max(4, Math.ceil(window.innerHeight / 150))
const cards = computed(() => firstScreenOnly.value && !store.selectedQuestionId
  ? store.questions.slice(0, screenRows) : store.questions)
if (firstScreenOnly.value) {
  let frame = 0
  let finish = 0
  watch(() => store.questions, items => {
    if (!items.length || frame) return
    frame = requestAnimationFrame(() => {
      finish = window.setTimeout(() => { firstScreenOnly.value = false }, 0)
    })
  }, { immediate: true })
  onBeforeUnmount(() => { cancelAnimationFrame(frame); clearTimeout(finish) })
}
const cleared = ref<number[]>([])
const selectionToggle = ref<InstanceType<typeof AppButton> | null>(null)
let clearedFor = store.appliedFilters
watch([() => store.appliedFilters, () => store.selectedCount], () => {
  if (store.selectedCount || store.appliedFilters !== clearedFor) cleared.value = []
})
function clearChecked() {
  clearedFor = store.appliedFilters
  cleared.value = [...store.selectedQuestionIds]
  store.clearSelection()
  void nextTick(() => selectionToggle.value?.focus())
}
function restoreChecked() {
  for (const id of cleared.value) store.toggleQuestionSelection(id, true)
  cleared.value = []
  void nextTick(() => selectionToggle.value?.focus())
}
function retry() {
  if (props.retryList) props.retryList()
  else void store.loadQuestions(store.appliedFilters)
}
function onEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
  if (event.target instanceof Element && event.target.closest('input, textarea, [contenteditable=true], [role=dialog]')) return
  const popover = document.querySelector<HTMLDetailsElement>('.qb-label-popover[open], .qb-card-menu[open], .qb-paper-more[open], .paper-library__maintenance[open]')
  if (popover) { popover.open = false; popover.querySelector<HTMLElement>('summary')?.focus(); event.preventDefault(); return }
  if (similarSource.value) closeSimilar()
  else if (!document.querySelector('[role="dialog"]') && !ledger.value?.querySelector('.qb-annotation.is-editing')) void store.selectQuestion(null)
}
onMounted(() => document.addEventListener('keydown', onEscape))
onBeforeUnmount(() => document.removeEventListener('keydown', onEscape))
const assembly = useAssemblyStore()
const similarSource = ref<QuestionBankListItem | null>(null)

const allOnPage = computed(() => (
  store.questions.length > 0 &&
  store.selectedOnPageCount === store.questions.length
))

async function changePage(next: number) {
  if (next < 1 || next > store.totalPages || next === store.page) return
  void store.selectQuestion(null)
  await store.loadQuestions({ ...store.appliedFilters, page: next })
  await nextTick()
  if (store.page !== next || store.listState !== 'ready') return
  const first = ledger.value?.querySelector<HTMLElement>('.qb-inline-card__title')
  first?.closest('.qb-question-card')?.scrollIntoView({ block: 'start' })
  first?.focus({ preventScroll: true })
}

async function ensureAssembly(): Promise<void> {
  if (assembly.loadState === 'idle') await assembly.load()
}

async function addSelectionToAssembly(): Promise<void> {
  if (store.selectedCount === 0) return
  await ensureAssembly()
  if (assembly.loadState !== 'ready' && assembly.loadState !== 'empty') return
  await assembly.addQuestions(store.selectedQuestionIds)
}

function openSimilar(question: QuestionBankListItem): void {
  similarSource.value = question
}

function closeSimilar(): void {
  similarSource.value = null
}

const BLANK_IN_CARD = '.qb-inline-card, .qb-annotation, .qb-expanded-body, .qb-expanded-columns, .qb-expanded-main, .qb-expanded-side, .qb-expanded-stem, .qb-evidence-summary, .qb-patterns'
function collapseOnBlank(event: MouseEvent) {
  const id = store.selectedQuestionId
  const card = id ? document.getElementById(`qb-question-${id}`) : null
  const target = event.target
  if (!card || !(target instanceof Element) || !window.getSelection()?.isCollapsed) return
  if (!target.matches(card.contains(target) ? BLANK_IN_CARD : '.qb-ledger, .qb-question-list')) return
  if (card.querySelector('.qb-annotation.is-editing')) return
  void store.selectQuestion(null)
}
</script>

<template>
  <section ref="ledger" class="qb-ledger" aria-labelledby="qb-ledger-title" @click="collapseOnBlank">
    <header class="qb-section-heading">
      <div class="flex flex-wrap items-baseline gap-x-3">
        <h2 id="qb-ledger-title">试题内容</h2>
        <FeedbackBanner v-if="store.listState === 'stale-error'" role="alert" tone="warning" description="题目更新失败，仍显示上次的结果。" action-label="重试" @action="retry" />
        <QuestionRestoreNotice v-if="showRestore" />
      </div>
      <div class="qb-ledger__heading-actions">
        <TCheckbox class="qb-select-page" :checked="allOnPage" @change="checked => store.selectCurrentPage(checked)">

          <span>选择本页</span>
        </TCheckbox>
        <strong>共 {{ store.total }} 题</strong>
      </div>
    </header>

    <Teleport defer to="#qb-batch-actions" :disabled="!selectionInTray">
    <div class="qb-selection-bar" :class="{ 'is-empty': !store.selectedCount && !cleared.length }">
      <span v-if="cleared.length" role="status">已取消选择 {{ cleared.length }} 题</span>
      <AppButton v-if="cleared.length" ref="selectionToggle" variant="ghost" size="small" @click="restoreChecked">撤销清空</AppButton>
      <span v-if="!cleared.length" role="status">
        已选 <strong>{{ store.selectedCount }}</strong> 题
        <template v-if="store.hiddenSelectionCount">，其中 {{ store.hiddenSelectionCount }} 题在其他页</template>
        <template v-if="store.selectionIsFull">，已达批量上限</template>
      </span>
      <span v-if="!cleared.length" class="qb-selection-bar__actions">
        <AppButton variant="primary" size="small" :disabled="!store.selectedCount || assembly.loadState === 'loading' || assembly.loadState === 'error'" @click="addSelectionToAssembly">加入组卷篮</AppButton>
        <AppButton ref="selectionToggle" type="button" variant="ghost" size="small" :disabled="!store.selectedCount" @click="clearChecked">清空选择</AppButton>
      </span>
    </div>
    </Teleport>
    <StatePanel v-if="store.listState === 'loading' && store.questions.length === 0" kind="loading" title="正在读取试题…" />
    <StatePanel v-else-if="store.listState === 'error'" kind="error" :title="store.listError" retry-label="重新加载" @retry="retry" />
    <StatePanel v-else-if="store.listState === 'empty'" kind="empty" :title="paperMode ? '这份试卷还没有入库题目' : '当前范围没有试题'" />
    <div v-else v-content-change="store.page" class="qb-question-list" :class="{ 'qb-paper-list': paperMode }">
      <QuestionCard v-for="question in cards" :key="question.id" :question="question" :paper-mode="paperMode" :badge-label="questionLabels?.[question.id]" @similar="openSimilar" />
    </div>

    <footer v-if="store.totalPages > 1" class="qb-pagination">
      <AppButton variant="secondary" :disabled="store.page <= 1" @click="changePage(store.page - 1)">
        上一页
      </AppButton>
      <span role="status">第 {{ store.page }} / {{ store.totalPages }} 页</span>
      <AppButton variant="secondary" :disabled="store.page >= store.totalPages" @click="changePage(store.page + 1)">
        下一页
      </AppButton>
    </footer>
  </section>

  <QuestionSimilarSheet :source="similarSource" @close="closeSimilar" />
</template>
