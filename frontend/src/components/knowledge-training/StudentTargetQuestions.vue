<script setup lang="ts">
import { vContentChange } from '../../lib/utils'
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ChevronDown, PanelLeftClose } from '@lucide/vue'
import { questionBankApi, type QuestionBankListResponse } from '../../api/question-bank'
import { fetchStudentKeyStepRepeats, type KeyStepRepeatItem } from '../../api/students'
import type { TrainingEvidenceReference, TrainingWeakPointSummary } from '../../api/training'
import { formatScore } from '../../lib/format'
import { masteryDetail } from '../knowledge-overview/model'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import StudentExamQuestion from './StudentExamQuestion.vue'
import { extraStemImages } from './question-images'

const props = defineProps<{
  studentId: string; volumeId: string; targetKey: string; label: string
  point?: TrainingWeakPointSummary
  readState: 'idle' | 'loading' | 'ready' | 'error'
}>()
defineEmits<{ close: []; retry: [] }>()
const tab = ref<'exam' | 'bank'>('exam')
const showAll = ref(false)
const page = ref(1)
const retryBank = ref(0)
const bank = shallowRef<QuestionBankListResponse | null>(null)
const bankState = ref<'loading' | 'ready' | 'error'>('loading')
const opened = ref('')
const body = ref<HTMLElement | null>(null)
const references = computed(() => (props.point?.source_question_refs ?? []).filter(r => r.source_kind !== 'historical_exam')
  .sort((a, b) => (b.occurred_at ?? '').localeCompare(a.occurred_at ?? '') || b.session_id - a.session_id
    || a.question_id.localeCompare(b.question_id, 'zh-CN', { numeric: true })))
const losses = computed(() => references.value.filter(row => row.full_score > 0 && row.score_awarded < row.full_score - 1e-6))
const records = computed(() => showAll.value || !losses.value.length ? references.value : losses.value)
function rowKey(row: Pick<TrainingEvidenceReference, 'session_id' | 'question_id'>) {
  return `${row.session_id}:${row.question_id}`
}
function scoreText(row: TrainingEvidenceReference) {
  if (typeof row.question_score_awarded === 'number' && row.question_full_score != null && row.question_full_score > 0) {
    return `${formatScore(row.question_score_awarded)} / ${formatScore(row.question_full_score)} 分`
  }
  return row.combined_group_id ? '合并给分' : '暂无单题得分'
}
watch(() => props.targetKey, () => { page.value = 1; showAll.value = false }, { flush: 'sync' })
watch([() => props.targetKey, () => records.value[0] ? rowKey(records.value[0]) : ''], ([, first]) => {
  opened.value = first
}, { immediate: true })
const readingPosition = { exam: 0, bank: 0 }
watch(tab, (current, previous) => {
  readingPosition[previous] = body.value?.scrollTop ?? 0
  void nextTick(() => { if (body.value) body.value.scrollTop = readingPosition[current] })
})
watch([page, () => props.targetKey], ([, key], [, previous]) => {
  if (key !== previous) readingPosition.exam = 0
  readingPosition.bank = 0
  void nextTick(() => { if (body.value) body.value.scrollTop = 0 })
})

// 卡点链路的同一个失分步骤可能关联多项内容，按原考试、小问、步骤只显示一次。
const lossSteps = shallowRef(new Map<string, KeyStepRepeatItem[]>())
const stepState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const retrySteps = ref(0)
const wantsSteps = ref(false)
function toggleRecord(row: TrainingEvidenceReference) {
  const key = rowKey(row)
  opened.value = opened.value === key ? '' : key
}
watch([tab, opened], ([view, key]) => {
  if (view === 'exam' && key) wantsSteps.value = true
}, { immediate: true })
watch([() => props.studentId, () => props.volumeId, wantsSteps, retrySteps], async ([student, volume, wanted], _, cleanup) => {
  lossSteps.value = new Map()
  if (!wanted) return
  const request = new AbortController()
  cleanup(() => request.abort())
  stepState.value = 'loading'
  try {
    const result = await fetchStudentKeyStepRepeats(student, volume, request.signal)
    if (request.signal.aborted) return
    const indexed = new Map<string, KeyStepRepeatItem[]>()
    for (const group of [...result.repeated, ...result.singles, ...(result.chains?.nodes ?? [])]) {
      for (const item of group.items) {
        const key = rowKey(item)
        const steps = indexed.get(key) ?? []
        if (!steps.some(step => step.step_id === item.step_id)) steps.push(item)
        indexed.set(key, steps)
      }
    }
    lossSteps.value = indexed
    stepState.value = 'ready'
  } catch { if (!request.signal.aborted) stepState.value = 'error' }
}, { immediate: true })
watch([page, () => props.targetKey, references], () => { bank.value = null })
watch([tab, page, () => props.targetKey, references, retryBank, () => props.readState], async ([view, currentPage, key, refs], _, cleanup) => {
  if (view !== 'bank' || bank.value) return
  bank.value = null
  bankState.value = 'loading'
  if (!props.point && props.readState !== 'ready') return
  const request = new AbortController()
  cleanup(() => request.abort())
  try {
    const result = await questionBankApi.listQuestions({
      typeKeys: [key], primaryTypeOnly: true, excludedQuestionIds: [...new Set(refs.map(r => r.bank_question_id))],
      page: currentPage, pageSize: 5, sort: 'difficulty_asc', collapseDuplicates: true,
    }, request.signal)
    if (request.signal.aborted) return
    bank.value = result
    bankState.value = 'ready'
  } catch { if (!request.signal.aborted) bankState.value = 'error' }
}, { immediate: true })
</script>

<template>
  <section class="student-target" aria-label="题型作答与题目">
    <header class="student-target__head">
      <div class="student-target__title"><h3>{{ label }}</h3>
        <AppIconButton label="收起左栏" @click="$emit('close')"><PanelLeftClose :size="18" /></AppIconButton>
      </div>
      <div class="app-segmented" role="group" aria-label="题型详情内容">
        <button type="button" :aria-pressed="tab === 'exam'" @click="tab = 'exam'">该生作答</button>
        <button type="button" :aria-pressed="tab === 'bank'" @click="tab = 'bank'">同题型题目</button>
      </div>
    </header>
    <div ref="body" v-content-change="targetKey + ':' + tab + ':' + page" class="student-target__body">
      <p v-if="point?.reason || point?.reference_difficulty != null" class="student-target__meta">{{ masteryDetail(point) }}</p>
      <StatePanel v-if="!point && readState === 'error'" kind="error" title="考试作答暂时无法读取" retry-label="重试" @retry="$emit('retry')" />
      <StatePanel v-else-if="!point && readState === 'loading'" kind="loading" title="正在读取本学期作答…" />
      <StatePanel v-else-if="!point && tab === 'exam'" kind="empty" compact title="本次学情中暂无该题型的作答资料">
        <template #actions><AppButton variant="secondary" @click="tab = 'bank'">查看同题型题目</AppButton></template>
      </StatePanel>
      <template v-else-if="tab === 'exam' && point">
        <div v-if="references.length" class="student-target__record-summary">
          <p class="student-target__meta">本学期 {{ references.length }} 条关联考试作答，{{ losses.length }} 条失分</p>
          <AppButton v-if="losses.length && losses.length < references.length" size="small" variant="ghost" :aria-pressed="showAll" @click="showAll = !showAll">
            {{ showAll ? '只看失分' : '查看全部作答' }}
          </AppButton>
        </div>
        <StatePanel v-else kind="empty" title="本学期暂无该题型的考试作答"
          :description="point.precise_training_evidence_count ? '已有该题型的已发布训练记录。' : undefined" compact />
        <article v-for="row in records" :key="rowKey(row)" class="student-target__item">
          <button type="button" class="student-target__record app-disclosure" :aria-expanded="opened === rowKey(row)" @click="toggleRecord(row)">
            <span>{{ row.session_name }} · {{ row.question_id }}</span><b>{{ scoreText(row) }}</b>
            <ChevronDown :size="16" aria-hidden="true" />
          </button>
          <Transition name="fx-disclosure">
            <StudentExamQuestion v-if="opened === rowKey(row)" :row="row" :student-id="studentId" :volume-id="volumeId"
              :target-key="targetKey" :steps="lossSteps.get(rowKey(row)) ?? []" :step-state="stepState" @retry-steps="retrySteps++" />
          </Transition>
        </article>
      </template>
      <StatePanel v-else-if="bankState === 'loading'" kind="loading" title="正在读取同题型题目…" />
      <StatePanel v-else-if="bankState === 'error'" kind="error" title="同题型题目暂时无法读取" retry-label="重试" @retry="retryBank++" />
      <template v-else-if="bank">
        <p class="student-target__meta">主题型相同的题目 {{ bank.total }} 道<span v-if="point">，已排除本题型关联的考试原题和中考参照原题</span>。</p>
        <StatePanel v-if="!bank.items.length" kind="empty" compact title="暂无其他同题型题目" />
        <article v-for="item in bank.items" :key="item.id" class="student-target__item student-target__bank-item question-reading">
          <header class="question-heading">
            <strong class="question-number">第 {{ item.question_number || item.id }} 题</strong>
            <span class="question-meta">{{ item.question_type }}　难度 {{ item.difficulty ?? '未标定' }}</span>
            <div class="question-actions">
              <QuestionAnswerPreview caption="答案" :title="`${item.paper_title || '题库'} · 第 ${item.question_number} 题`" :question="item"
                :load-question="signal => questionBankApi.getAnswerPreview(item.id, signal)" />
            </div>
          </header>
          <div class="question-meta">{{ item.paper_title || '题库' }}</div>
          <QuestionContentRenderer :blocks="item.rich_content?.question_blocks" :fallback="item.question_text" :supplemental-image-urls="extraStemImages(item)" />
        </article>
        <nav v-if="bank.total_pages > 1" class="student-target__pages" aria-label="同题型题目分页">
          <AppButton size="small" :disabled="page === 1" @click="page--">上一页</AppButton><span>{{ page }} / {{ bank.total_pages }}</span>
          <AppButton size="small" :disabled="page >= bank.total_pages" @click="page++">下一页</AppButton>
        </nav>
      </template>
    </div>
  </section>
</template>

<style scoped>
.student-target { display: flex; min-width: 0; min-height: 0; flex-direction: column; border-right: 1px solid var(--color-border-default); }
.student-target__head { padding: var(--space-5) var(--space-6) var(--space-4); border-bottom: 1px solid var(--color-border-subtle); }
.student-target__title, .student-target__bank-item header, .student-target__pages { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); }
.student-target__title { margin-bottom: var(--space-3); }
.student-target__title h3 { margin: 0; font-size: var(--font-size-h3); overflow-wrap: anywhere; }
.student-target__body { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: var(--space-4) var(--space-6); }
.student-target__meta, .student-target__bank-item header span, .student-target__pages span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.student-target__meta { margin: 0 0 var(--space-3); }
.student-target__record-summary { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); margin-bottom: var(--space-2); }
.student-target__record-summary .student-target__meta { margin: 0; }
.student-target__item { border-bottom: 1px solid var(--color-border-subtle); }
.student-target__record { display: flex; align-items: center; gap: var(--space-2); width: 100%; min-height: 44px; text-align: left; }
.student-target__record span { flex: 1; overflow-wrap: anywhere; }
.student-target__record b { white-space: nowrap; font-variant-numeric: tabular-nums; }
.student-target__record[aria-expanded="true"] svg { transform: rotate(180deg); }
.student-target__bank-item { display: grid; gap: var(--space-3); padding: var(--space-4) 0; }
.student-target__bank-item header { align-items: baseline; font-size: var(--font-size-dense); }
.student-target__bank-item header span { white-space: nowrap; }
.student-target__bank-item > button { justify-self: start; }
.student-target__pages { justify-content: center; padding: var(--space-4) 0; }
</style>
