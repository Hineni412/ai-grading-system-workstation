<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight, FileSearch } from '@lucide/vue'
import { useElementVisibility, useEventListener } from '@vueuse/core'
import { getCauseOverview, type CauseOverview } from '../../api/cause-overview'
import type { ResultsCenterStudent } from '../../api/results-center'
import { fetchReviewItems, fetchReviewRubric } from '../../api/review'
import { vSelectInput } from '../../lib/utils'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import CauseDetailDrawer, { type AnswerRoster, type CauseDetailTarget } from './CauseDetailDrawer.vue'
import FindingsRoster from './FindingsRoster.vue'
import { classDisplayLabel, compareByRate, formatRate, formatScore, resolvedItemScore } from './results-overview'
import {
  firstLossSteps, questionCauses, repeatedThemes, standoutAnswers, wrongChoiceRosters,
  type AnswerSample, type FindingsQuestion,
} from './overview-findings'

const props = defineProps<{
  sessionId: number
  sessionName: string
  scope: string | null
  revision?: number
  rows: FindingsQuestion[]
  students: ResultsCenterStudent[]
}>()
const emit = defineEmits<{
  locate: [qid: string]
  diagnose: [qid: string]
}>()
const host = ref<HTMLElement>()
const visible = ref(false)
let observer: IntersectionObserver | undefined
onMounted(() => {
  observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) {
      visible.value = true
      observer?.disconnect()
    }
  })
  if (host.value) observer.observe(host.value)
})
onBeforeUnmount(() => observer?.disconnect())

const data = shallowRef<CauseOverview | null>(null)
const failed = ref(false)
const retry = ref(0)
const questionsByRate = computed(() => [...props.rows].sort(compareByRate))
const forReview = computed(() => questionsByRate.value.filter(q => q.rate !== null && q.rate < .6 && q.structure.resolved > 0))
const withLoss = computed(() => props.rows.filter(q => q.structure.partial + q.structure.zero > 0)
  .sort((a, b) => b.structure.partial + b.structure.zero - a.structure.partial - a.structure.zero))
const themes = computed(() => data.value?.categories.flatMap(c => c.themes) ?? [])
const byQuestion = computed(() => new Map(withLoss.value.map(row => [row.questionId,
  row.combinedGroup || !themes.value.length ? [] : questionCauses(themes.value, row.questionId, props.students)])))
const incidents = computed(() => forReview.value.map(row => {
  if (row.questionType === 'choice' || row.questionType === 'single_choice') {
    const entries = wrongChoiceRosters(row, props.students)
    const uncounted = row.structure.zero + row.structure.partial
      - entries.reduce((sum, entry) => sum + entry.members.length, 0)
    return { row, entries, choice: true, uncounted }
  }
  const entries = row.questionType === null ? [] : byQuestion.value.get(row.questionId) ?? []
  return { row, entries, choice: false, uncounted: 0 }
}))
const coverageOptions = computed(() => questionsByRate.value.filter(q => byQuestion.value.get(q.questionId)?.length))
const coverageId = ref('')
const coverage = computed(() => coverageOptions.value.find(q => q.questionId === coverageId.value) ?? coverageOptions.value[0])
const stepsId = ref('')
const stepsOptions = computed(() => questionsByRate.value.filter(q => q.structure.partial > 0 && !q.combinedGroup
  && !['choice', 'fill_blank', 'judgement', 'true_false'].includes(q.questionType ?? '')))
const stepQuestion = computed(() => stepsOptions.value.find(q => q.questionId === stepsId.value) ?? stepsOptions.value[0])
const stepsIndex = computed(() => stepsOptions.value.findIndex(q => q === stepQuestion.value))
const coverageIndex = computed(() => coverageOptions.value.findIndex(q => q === coverage.value))
const stepRows = shallowRef<ReturnType<typeof firstLossSteps>>([])
const located = computed(() => stepRows.value.reduce((n, step) => n + step.members.length, 0))
const stepsState = ref<'loading' | 'ready' | 'error'>('loading')
const stepRetry = ref(0)
watch([visible, () => stepQuestion.value?.questionId, () => props.sessionId, () => props.scope, () => props.revision, stepRetry],
  async ([on, qid, sessionId], _, onCleanup) => {
    stepRows.value = []
    stepsState.value = 'loading'
    if (!on || !qid) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const rubric = await fetchReviewRubric(sessionId, qid, controller.signal)
      if (controller.signal.aborted) return
      if (rubric?.points.length && rubric.points.every(p => p.process_required === true)) {
        const items = await fetchReviewItems(sessionId, qid, { scope: 'all', signal: controller.signal })
        if (controller.signal.aborted) return
        stepRows.value = firstLossSteps(rubric, items, props.students)
      }
      stepsState.value = 'ready'
    } catch {
      if (!controller.signal.aborted) stepsState.value = 'error'
    }
  }, { immediate: true })
const repeated = computed(() => repeatedThemes(data.value, new Set(props.students.map(s => s.student_id))))
const standouts = computed(() => standoutAnswers(props.students, props.rows, withLoss.value.slice(0, 2)))
const studentById = computed(() => new Map(props.students.map(s => [s.student_id, s])))
const track = ref<HTMLElement>()
const trackInView = useElementVisibility(track)
const first = ref(0)
const lastStart = computed(() => Math.max(0, incidents.value.length - 2))
function cardStride() {
  const cards = track.value?.children
  return cards && cards.length > 1
    ? cards[1]!.getBoundingClientRect().left - cards[0]!.getBoundingClientRect().left : 0
}
function syncPosition() {
  const stride = cardStride()
  first.value = stride ? Math.min(lastStart.value, Math.max(0, Math.round(track.value!.scrollLeft / stride))) : 0
}
function pageBy(direction: number, behavior: ScrollBehavior = 'auto') {
  const index = Math.max(0, Math.min(lastStart.value, first.value + 2 * direction))
  if (index === first.value) return
  track.value?.scrollTo({ left: index * cardStride(), behavior })
  if (behavior === 'instant') syncPosition()
}
watch([() => props.scope, () => props.sessionId, () => props.revision], () => {
  first.value = 0
  track.value?.scrollTo({ left: 0, behavior: 'instant' })
}, { flush: 'post' })
const target = shallowRef<CauseDetailTarget | null>(null)
let drawerTrigger: HTMLElement | null = null

function stepFollowup(picker: 'steps' | 'coverage', offset: number) {
  const options = picker === 'steps' ? stepsOptions.value : coverageOptions.value
  const index = picker === 'steps' ? stepsIndex.value : coverageIndex.value
  const id = picker === 'steps' ? stepsId : coverageId
  const next = options[index + offset]
  if (index >= 0 && next) id.value = next.questionId
}

useEventListener('keydown', (event: KeyboardEvent) => {
  const key = event.key.toLowerCase()
  if ((key !== 'a' && key !== 'd') || target.value || event.defaultPrevented || event.isComposing
    || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const origin = event.target instanceof Element ? event.target : null
  if (origin?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="dialog"], [role="combobox"], [role="listbox"], .t-popup')) return
  const region = origin?.closest('[data-findings-navigation]') ?? host.value?.querySelector('[data-findings-navigation]:hover')
  const picker = region?.getAttribute('data-findings-navigation')
  const offset = key === 'a' ? -1 : 1
  if (picker === 'steps' || picker === 'coverage') {
    stepFollowup(picker, offset)
  } else if (lastStart.value && trackInView.value) {
    pageBy(offset, 'instant')
  } else return
  event.preventDefault()
})

watch([visible, () => props.sessionId, () => props.scope, () => props.revision, retry,
  () => withLoss.value.length > 0], async ([on, sessionId, scope, , , hasLoss], _, onCleanup) => {
  data.value = null
  failed.value = false
  target.value = null
  if (!on || !hasLoss) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await getCauseOverview(sessionId, scope, controller.signal)
    if (!controller.signal.aborted) data.value = result
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}, { immediate: true })

function openSample(s: AnswerSample, event: MouseEvent) {
  const students = new Map(standouts.value.map(({ student }) => [student.student_id, student]))
  openRoster(event, {
    title: '作答亮点', reason: '', students: [...students.values()],
    initialId: s.student.student_id, questionId: s.item.question_id,
    samples: standouts.value.map(({ student, item }) => ({ studentId: student.student_id, questionId: item.question_id })),
  })
}
function currentPaper(questionIds: string[]) {
  return { sessionId: props.sessionId, sessionName: props.sessionName, questionIds }
}
function openRepeat(group: ReturnType<typeof repeatedThemes>[number], entry: typeof group.entries[number], id: number, event: MouseEvent) {
  const order = new Map(questionsByRate.value.map((row, index) => [row.questionId, index]))
  const students = entry.members.map(s => ({ ...s, student_code: studentById.value.get(s.student_id)?.student_code,
    papers: [currentPaper([...s.question_ids].sort((a, b) => (order.get(a) ?? order.size) - (order.get(b) ?? order.size))),
      ...(group.key === 'earlier' ? s.earlier.map(p => ({ sessionId: p.session_id, sessionName: p.session_name, questionIds: p.question_ids })) : [])],
  }))
  openRoster(event, { title: group.label, reason: entry.theme.theme, students, initialId: id })
}
function openQuestionRoster(
  event: MouseEvent, source: 'review' | 'choice' | 'steps' | 'coverage', questionId: string, reason: string,
  members: ResultsCenterStudent[], initialId: number,
) {
  const options = source === 'steps' ? stepsOptions.value : source === 'coverage' ? coverageOptions.value : forReview.value
  const ordered = options.filter(q => !q.combinedGroup).map(q => q.questionId)
  const paper = currentPaper(ordered)
  const students = members.map(student => {
    if (source === 'steps' || source === 'coverage') return { ...student, papers: [paper] }
    const eligible = new Set(student.items.filter(item => {
      const score = resolvedItemScore(item)
      return score !== null && score < item.max_score
    }).map(item => item.question_id))
    return { ...student, papers: [currentPaper(ordered.filter(qid => qid === questionId || eligible.has(qid)))] }
  })
  const kind = source === 'steps' ? '首次失分' : source === 'choice' ? '错选作答' : '错因作答'
  openRoster(event, { title: `${questionId} · ${kind}`, questionId, reason, students, initialId })
}
function openRoster(event: MouseEvent, roster: AnswerRoster) {
  drawerTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  target.value = { kind: 'roster', ...roster }
}
function restoreFocus() {
  const trigger = drawerTrigger
  void nextTick(() => trigger?.focus({ preventScroll: true }))
}
</script>

<template>
  <section ref="host" class="overview__section findings" aria-labelledby="overview-findings-title">
    <header class="overview__section-head">
      <h2 id="overview-findings-title" class="overview__title">这次值得留意</h2>
      <span class="findings__meta">{{ scope === null ? '全部班级' : classDisplayLabel(scope) }}</span>
    </header>
    <div v-if="failed" class="findings__meta" role="status">已整理错因读取失败。
      <AppButton size="small" @click="retry++">重新读取</AppButton>
    </div>
    <p v-if="!forReview.length" class="findings__meta">{{ rows.some(r => r.rate !== null) ? '当前范围没有得分率低于 60% 的题。' : '当前范围暂无已出分题目。' }}</p>
    <div v-else class="findings__rail" data-findings-navigation="rail">
      <div class="findings__rail-head">
        <div class="findings__rail-title">
          <h3 class="findings__label">建议讲评的题</h3>
          <span class="findings__meta">得分率低于 60% · 从低到高 · 共 {{ incidents.length }} 项</span>
        </div>
        <div v-if="incidents.length > 2" class="findings__navigation" role="group" aria-label="翻看失分题">
          <span class="findings__meta" title="按 A 或 D 翻看建议讲评的题">A / D</span>
          <span class="findings__meta" aria-live="polite">{{ first + 1 }}–{{ first + 2 }} / {{ incidents.length }}</span>
          <AppButton size="small" aria-label="上一组题" aria-controls="findings-question-track" aria-keyshortcuts="A" title="上一组题（A）" :disabled="first === 0" @click="pageBy(-1)"><ChevronLeft :size="16" aria-hidden="true" /></AppButton>
          <AppButton size="small" aria-label="下一组题" aria-controls="findings-question-track" aria-keyshortcuts="D" title="下一组题（D）" :disabled="first >= lastStart" @click="pageBy(1)"><ChevronRight :size="16" aria-hidden="true" /></AppButton>
        </div>
      </div>
      <div id="findings-question-track" ref="track" class="findings__questions" role="region"
        aria-label="失分题，按得分率从低到高" :tabindex="lastStart ? 0 : undefined"
        @scroll.passive="syncPosition" @keydown.left.self.prevent="pageBy(-1)" @keydown.right.self.prevent="pageBy(1)">
        <article v-for="({ row, entries, choice, uncounted }, index) in incidents" :key="row.questionId" class="findings__question" :inert="index < first || index >= first + 2">
          <header class="findings__line">
            <h4><strong>{{ row.questionId }}</strong><span v-if="row.combinedGroup">合并给分</span><span v-else-if="row.primaryType">{{ row.primaryType }}</span></h4>
            <div>
              <AppButton variant="ghost" size="small" :aria-label="`表中看这题 ${row.questionId}`" @click="emit('locate', row.questionId)">表中看这题</AppButton>
              <AppButton size="small" :aria-label="`查看 ${row.questionId} 试题诊断`" @click="emit('diagnose', row.questionId)">查看诊断</AppButton>
            </div>
          </header>
          <p class="findings__meta findings__metrics">
            <span class="findings__rate"><strong>{{ formatRate(row.rate) === '60%' ? '低于 60%' : formatRate(row.rate) }}</strong> 得分率</span>
            <span>已给分 {{ row.structure.resolved }} 人中，<strong>{{ row.structure.partial + row.structure.zero }} 人</strong>未满分</span>
          </p>
          <ul v-if="entries.length" class="findings__causes">
            <li v-for="entry in entries" :key="entry.key">
              <FindingsRoster :members="entry.members" :label="entry.reason"
                @open="(id, event) => openQuestionRoster(event, choice ? 'choice' : 'review', row.questionId, entry.reason, entry.members, id)">
                <span v-if="choice">{{ entry.reason }}</span>
                <QuestionHtmlBlock v-else class="findings__description" :text="entry.reason" inline typeset-text />
              </FindingsRoster>
            </li>
          </ul>
          <p v-else class="findings__meta findings__fallback">
            {{ row.structure.zero }} 人得 0 分 · {{ row.structure.partial }} 人部分得分
            <small v-if="choice">暂无可统计的错选记录</small>
            <small v-else-if="!row.combinedGroup && !failed && visible">{{ data ? '暂无可对应作答的数学或过程错因' : '正在读取已整理错因…' }}</small>
          </p>
          <p v-if="choice && entries.length && uncounted > 0" class="findings__meta">
            另有 {{ uncounted }} 人未归入以上选项
          </p>
        </article>
      </div>
      <small v-if="incidents.some(e => !e.choice && e.entries.length > 1)" class="findings__meta">同一学生可能出现在多个错因名单里。</small>
    </div>
    <div v-if="withLoss.length" class="findings__pair">
      <article class="findings__followup" aria-label="学生从哪一步开始失分" data-findings-navigation="steps">
        <header class="findings__followup-head">
          <h3 class="findings__label">学生从哪一步开始失分</h3>
          <div v-if="stepQuestion" class="findings__picker" role="group" aria-label="切换逐点查看的题目">
            <AppIconButton v-if="stepsOptions.length > 1" label="上一题" title="上一题（A）" size="small" aria-keyshortcuts="A"
              :disabled="stepsIndex <= 0" @click="stepFollowup('steps', -1)"><ChevronLeft :size="16" aria-hidden="true" /></AppIconButton>
            <AppSelect v-select-input size="small" aria-label="选择逐点查看的题目"
              :value="stepQuestion.questionId" :options="stepsOptions.map(q => ({ label: q.questionId, value: q.questionId }))"
              @change="v => { if (typeof v === 'string') stepsId = v }" />
            <AppIconButton v-if="stepsOptions.length > 1" label="下一题" title="下一题（D）" size="small" aria-keyshortcuts="D"
              :disabled="stepsIndex >= stepsOptions.length - 1" @click="stepFollowup('steps', 1)"><ChevronRight :size="16" aria-hidden="true" /></AppIconButton>
          </div>
        </header>
        <div class="findings__note">
          <template v-if="!stepQuestion">当前范围没有部分得分的解答题。</template>
          <template v-else-if="stepsState === 'loading'">正在读取本题逐点记录…</template>
          <template v-else-if="stepsState === 'error'">本题逐点记录读取失败。<AppButton size="small" @click="stepRetry++">重新读取</AppButton></template>
          <template v-else-if="!stepRows.length">本题没有可用的过程评分步骤。</template>
          <template v-else>{{ stepQuestion.structure.partial }} 人部分得分，{{ located }} 人可定位到首次失分步骤。</template>
        </div>
        <ol v-if="stepQuestion && stepRows.length" :key="stepQuestion.questionId" class="findings__entries">
          <li v-for="(step, i) in stepRows" :key="step.point.part_id + step.point.step_id">
            <FindingsRoster :members="step.members" :label="`第 ${i + 1} 步首次失分`"
              @open="(id, event) => openQuestionRoster(event, 'steps', stepQuestion!.questionId, step.point.core_goal, step.members, id)">
              <span class="findings__ordinal">第 {{ i + 1 }} 步</span>
              <QuestionHtmlBlock :text="step.point.core_goal" inline typeset-text />
            </FindingsRoster>
          </li>
        </ol>
      </article>
      <article class="findings__followup" aria-label="同一错因涉及多少人" data-findings-navigation="coverage">
        <header class="findings__followup-head">
          <h3 class="findings__label">同一错因涉及多少人</h3>
          <div v-if="coverage" class="findings__picker" role="group" aria-label="切换错因占比的题目">
            <AppIconButton v-if="coverageOptions.length > 1" label="上一题" title="上一题（A）" size="small" aria-keyshortcuts="A"
              :disabled="coverageIndex <= 0" @click="stepFollowup('coverage', -1)"><ChevronLeft :size="16" aria-hidden="true" /></AppIconButton>
            <AppSelect v-select-input size="small" aria-label="选择查看错因占比的题目"
              :value="coverage.questionId" :options="coverageOptions.map(q => ({ label: q.questionId, value: q.questionId }))"
              @change="v => { if (typeof v === 'string') coverageId = v }" />
            <AppIconButton v-if="coverageOptions.length > 1" label="下一题" title="下一题（D）" size="small" aria-keyshortcuts="D"
              :disabled="coverageIndex >= coverageOptions.length - 1" @click="stepFollowup('coverage', 1)"><ChevronRight :size="16" aria-hidden="true" /></AppIconButton>
          </div>
        </header>
        <p class="findings__note" v-if="coverage">本题 {{ coverage.structure.partial + coverage.structure.zero }} 人未满分。各错因分别计算占比，同一学生可计入多项。</p>
        <p class="findings__note" v-else>{{ failed ? '暂时无法读取错因。' : data ? '暂无可对应学生作答的已整理错因。' : '正在读取已整理错因…' }}</p>
        <ul v-if="coverage" :key="coverage.questionId" class="findings__entries">
          <li v-for="cause in byQuestion.get(coverage.questionId)" :key="cause.key">
            <FindingsRoster :members="cause.members" :label="cause.reason"
              @open="(id, event) => openQuestionRoster(event, 'coverage', coverage!.questionId, cause.reason, cause.members, id)">
              <strong class="findings__share">{{ formatRate(cause.members.length / (coverage.structure.partial + coverage.structure.zero)) }}</strong>
              <QuestionHtmlBlock :text="cause.reason" inline typeset-text />
            </FindingsRoster>
          </li>
        </ul>
      </article>
    </div>
    <div v-if="repeated.length || standouts.length" class="findings__followups">
      <article v-for="group in repeated" :key="group.key" class="findings__followup">
        <header class="findings__followup-head">
          <h3 class="findings__label">{{ group.label }}</h3>
          <span class="findings__meta">{{ group.total > 3 ? `人数最多的 3 / ${group.total} 类` : `${group.total} 类错因` }}</span>
        </header>
        <ul class="findings__entries">
          <li v-for="entry in group.entries" :key="entry.theme.key">
            <FindingsRoster :members="entry.members" :label="entry.theme.theme" @open="(id, event) => openRepeat(group, entry, id, event)">
              <QuestionHtmlBlock class="findings__description" :text="entry.theme.theme" inline typeset-text />
              <p class="findings__meta">本场 {{ entry.questionLabel }}<template v-if="entry.history"> · 曾见于 {{ entry.history }}</template></p>
            </FindingsRoster>
          </li>
        </ul>
      </article>
      <article v-if="standouts.length" class="findings__followup">
        <header class="findings__followup-head">
          <h3 class="findings__label">作答亮点</h3>
          <span class="findings__meta">{{ standouts.length }} 份作答</span>
        </header>
        <ul class="findings__entries">
          <li v-for="sample in standouts" :key="sample.item.review_item_id">
            <div class="findings__entry-line">
              <span>{{ sample.item.question_id }} · {{ sample.student.student_name }}</span>
              <AppIconButton size="small" :label="`看作答 · ${sample.item.question_id} · ${sample.student.student_name}`" title="看作答"
                aria-haspopup="dialog" @click="openSample(sample, $event)">
                <FileSearch :size="16" :stroke-width="1.8" aria-hidden="true" />
              </AppIconButton>
            </div>
            <p class="findings__meta">{{ formatScore(sample.item.score_awarded) }} / {{ formatScore(sample.item.max_score) }} 分 · {{ sample.reason }}</p>
          </li>
        </ul>
      </article>
    </div>
    <CauseDetailDrawer :session-id="sessionId" :session-name="sessionName"
      :themes="[]" :target="target" :class-name="scope ?? ''" @close="target = null" @restore-focus="restoreFocus" />
  </section>
</template>

<style scoped>
.findings, .findings__rail { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--space-2); min-width: 0; }
.findings .overview__section-head { margin-bottom: var(--space-1); }
.findings__label, .findings__meta {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.findings__label { color: var(--color-text-primary); font-size: var(--font-size-dense); font-weight: var(--font-weight-medium); }
.findings__rail-head, .findings__rail-title, .findings__navigation, .findings__followup-head {
  display: flex;
  gap: var(--space-2);
  align-items: center;
}
.findings__rail-head, .findings__followup-head { justify-content: space-between; }
.findings__rail-title { gap: var(--space-3); flex-wrap: wrap; }
.findings__navigation { font-variant-numeric: tabular-nums; white-space: nowrap; }
.findings__navigation .app-button { min-width: 2rem; padding-inline: var(--space-1); }
.findings__questions {
  display: grid;
  align-items: start;
  grid-auto-flow: column;
  grid-auto-columns: calc((100% - var(--space-3)) / 2);
  gap: var(--space-3);
  overflow-x: auto;
  overscroll-behavior-x: contain;
  scroll-snap-type: x mandatory;
  scrollbar-width: thin;
}
.findings__questions:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
@media (prefers-reduced-motion: no-preference) {
  .findings__questions { scroll-behavior: smooth; }
}
.findings__question {
  min-width: 0;
  scroll-snap-align: start;
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
}
.findings__line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-3);
}
.findings__question h4 {
  display: flex;
  align-items: baseline;
  flex: 1 1 12rem;
  flex-wrap: wrap;
  gap: 0 var(--space-2);
  margin: 0;
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-regular);
  overflow-wrap: anywhere;
}
.findings__question h4 span { color: var(--color-text-secondary); }
.findings__metrics {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--space-1) var(--space-4);
  padding-block: var(--space-1) var(--space-2);
  font-variant-numeric: tabular-nums;
}
.findings__metrics strong { color: var(--color-text-primary); }
.findings__rate strong { color: var(--primary); font-size: var(--font-size-h3); }
.findings__causes { margin: 0; padding: 0; list-style: none; }
.findings__causes li {
  border-top: 1px solid var(--color-border-subtle);
  padding-block: var(--space-1);
  font-size: var(--font-size-dense);
}
.findings__description { min-width: 0; overflow-x: auto; overflow-wrap: anywhere; }
.findings__fallback {
  border-top: 1px solid var(--color-border-subtle);
  padding-top: var(--space-2);
}
.findings__fallback small { display: block; margin-top: var(--space-1); font-size: inherit; }
.findings__followups, .findings__pair {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-3);
  align-items: start;
  margin-top: var(--space-3);
}
.findings__pair { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.findings__picker { display: flex; flex: none; align-items: center; gap: var(--space-1); }
.findings__picker .app-select { width: 7rem; flex: none; }
.findings__note { margin: var(--space-2) var(--space-3) 0; padding-bottom: var(--space-2); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.findings__note + .findings__entries > :first-child { border-top: 1px solid var(--color-border-subtle); }
.findings__ordinal, .findings__share { display: inline-block; margin-right: var(--space-2); color: var(--color-accent); font-variant-numeric: tabular-nums; white-space: nowrap; }
.findings__ordinal { font-size: var(--font-size-caption); }
.findings__followup {
  min-width: 0;
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-panel);
  overflow: hidden;
  font-size: var(--font-size-dense);
}
.findings__followup-head {
  padding: var(--space-2) var(--space-3);
  background: var(--color-bg-subtle);
}
.findings__entries { margin: 0; padding: 0 var(--space-3); list-style: none; }
.findings__entries li { padding: var(--space-2) 0; }
.findings__entries li + li { border-top: 1px solid var(--color-border-subtle); }
.findings__entry-line { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--space-1); }
.findings__entry-line + p { overflow-wrap: anywhere; }
@media (max-width: 900px) {
  .findings__followups, .findings__pair { grid-template-columns: minmax(0, 1fr); }
}
</style>
