<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronRight, Info } from '@lucide/vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import {
  getCauseOverview,
  type MechanismCross,
  type CauseOverview,
  type CauseTheme,
  type CauseThemeManifestation,
} from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import CauseRanking from './CauseRanking.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'

import CauseSteps from './CauseSteps.vue'
import CauseMatrix from './CauseMatrix.vue'
import FindingExamples from './FindingExamples.vue'
import { useResultsCenterStore } from '../../stores/results-center'
import { repeatStudents, isMechanism } from './mechanisms'
import { useFindings, useScoredFindings } from './useFindings'
import type { CauseLink, CauseView } from './results-navigation'

const props = defineProps<{
  sessionId: number | null
  revision?: number
  className?: string
  location?: CauseLink
  importSession?: boolean
}>()
const emit = defineEmits<{
  previewPipeline: []
  'update:className': [value: string]
  navigate: [location: CauseLink]
  openQuestion: [questionId: string]
}>()
const view = computed(() => props.location?.causeView ?? 'mechanisms')
const views = { mechanisms: '按失误机制', steps: '按关键步骤', cross: '交叉分析' }
function switchView(next: CauseView) {
  if (next === view.value) return
  if (next === 'steps') emit('navigate', { causeView: next, step: '' })
  else if (next === 'mechanisms') emit('navigate', { causeView: next, mechanism: '' })
  else emit('navigate', { causeView: next })
}

const overview = ref<CauseOverview | null>(null)
const loading = ref(false)
const errorText = ref('')
const scope = computed({
  get: () => props.className ?? '',
  set: (value: string) => emit('update:className', value),
})
const classNames = ref<string[]>([])
const panel = ref<'info' | 'students' | 'topic' | null>(null)
const topicKey = ref('')
const question = ref('')
const showAllStudents = ref(false)
const detailTarget = ref<CauseDetailTarget | null>(null)
const showAllRepeatStudents = ref(false)
let detailOrigin: HTMLElement | null = null
let controller: AbortController | null = null

const categories = computed(() => overview.value?.categories ?? [])
const themes = computed(() => categories.value.flatMap(c => c.themes.filter(isMechanism)))
const withErrors = computed(() => new Set(themes.value.flatMap(t => t.students.map(s => s.student_id))).size)
const current = computed(() => themes.value.find(t => t.key === topicKey.value))
const isRepeated = (s: { question_ids: string[]; earlier: unknown[] }) => s.question_ids.length >= 2 || s.earlier.length > 0
const rail = computed(() => repeatStudents(overview.value?.repeat_students ?? []))
const store = useResultsCenterStore()
const { response, failed, retry } = useFindings(() => props.sessionId, () => scope.value || null, () => props.revision,
  () => !props.importSession && (view.value === 'cross' || panel.value === 'topic'))
const { data: findings, questions } = useScoredFindings(
  () => store.sessionId === props.sessionId ? store.results : null, () => scope.value, () => response.value,
)
const topicExamples = computed(() => findings.value.facts.filter(f =>
  f.kind === current.value?.theme && f.question_id === question.value))

function showState(theme: CauseTheme, event: MouseEvent) {
  const session = overview.value?.session
  if (!session || !theme.students.length) return
  const students = theme.students.map(s => ({
    ...s, papers: [{ sessionId: session.id, sessionName: session.name, questionIds: s.question_ids }],
  }))
  showDetail({ kind: 'roster', title: '作答状态', reason: theme.theme, students, initialId: students[0]!.student_id }, event)
}

const students = computed(() => (current.value?.students ?? [])
  .filter(s => !question.value || s.question_ids.includes(question.value))
  .sort((a, b) => Number(isRepeated(b)) - Number(isRepeated(a))))
const reasons = computed(() => (current.value?.manifestations ?? []).flatMap(m => {
  if (!question.value) return [m]
  const hit = m.questions.find(q => q.question_id === question.value)
  return hit ? [{ ...m, student_count: hit.count, questions: [hit] }] : []
}).sort((a, b) => b.student_count - a.student_count))

function inspect(theme: CauseTheme, qid = '') {
  topicKey.value = theme.key
  question.value = qid
  showAllStudents.value = false
  panel.value = 'topic'
}

watch(current, theme => {
  if (!theme && panel.value === 'topic') panel.value = null
  if (!theme?.questions.some(q => q.question_id === question.value)) question.value = ''
})
watch(question, () => { showAllStudents.value = false })

const axes = { step: '关键步骤', type: '题型', knowledge: '知识点', point: '判定点' }
const axis = ref<MechanismCross['axis']>('step')
const highFrequency = computed(() => overview.value?.crosses?.filter(c =>
  c.axis === axis.value && themes.value.some(t => t.theme === c.mechanism)) ?? [])
watch(view, () => {
  axis.value = 'step'
  panel.value = null
  detailTarget.value = null
})
function openCross(cross: MechanismCross, event: Event) {
  const theme = themes.value.find(t => t.theme === cross.mechanism)
  if (theme) showReason(theme, { ...cross, reason: cross.label, source: 'fixed' }, event)
}

async function load(): Promise<void> {
  controller?.abort()
  if (props.sessionId === null) {
    overview.value = null
    loading.value = false
    errorText.value = ''
    return
  }
  const current = new AbortController()
  controller = current
  loading.value = true
  errorText.value = ''
  try {
    const loaded = await getCauseOverview(props.sessionId, scope.value || null, current.signal)
    if (!current.signal.aborted) {
      overview.value = loaded
      classNames.value = loaded.class_names
    }
  } catch (err) {
    if (!current.signal.aborted) errorText.value = err instanceof Error ? err.message : '读取错因分析失败'
  } finally {
    if (controller === current) loading.value = false
  }
}
watch([() => props.sessionId, scope, () => props.revision], ([sessionId], [previousSession]) => {
  if (sessionId !== previousSession) classNames.value = []
  overview.value = null
  panel.value = null
  topicKey.value = ''
  question.value = ''
  detailTarget.value = null
  detailOrigin = null
  showAllRepeatStudents.value = false
  void load()
}, { immediate: true })
onBeforeUnmount(() => controller?.abort())

function showDetail(target: CauseDetailTarget, event: Event): void {
  detailOrigin = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  detailTarget.value = target
}
function showReason(theme: CauseTheme, cause: CauseThemeManifestation, event: Event): void {
  const students = theme.students.flatMap(s => {
    const questions = cause.questions.filter(q => q.student_ids?.includes(s.student_id))
    if (!questions.length) return []
    return [{
      student_id: s.student_id, student_name: s.student_name, class_name: s.class_name,
      papers: [{ sessionId: props.sessionId!, sessionName: overview.value!.session.name,
        questionIds: questions.map(q => q.question_id) }],
      examples: Object.fromEntries(questions.map(q => [q.question_id,
        q.examples?.filter(e => e.student_ids.includes(s.student_id)).map(e => e.description) ?? []])),
    }]
  })
  const first = students[0]
  if (first) {
    showDetail({ kind: 'roster', title: theme.theme, reason: cause.reason, students, initialId: first.student_id }, event)
  } else if (cause.questions[0]) {
    showDetail({ kind: 'question', questionId: cause.questions[0].question_id }, event)
  }
}
function restoreDetailFocus(): void {
  detailOrigin?.focus({ preventScroll: true })
}
</script>

<template>
  <div class="cause-overview">
    <div class="cause-overview__toolbar">
      <div class="cause-views" role="group" aria-label="错因分析视角">
        <button v-for="(label, key) in views" :key="key" :aria-pressed="view === key"
          @click="switchView(key)">{{ label }}</button>
      </div>
      <div class="cause-overview__scope">
        <AppClassFilter :model-value="scope" :classes="classNames" all-value=""
          aria-label="错因分析班级" @update:model-value="scope = $event ?? ''" />
        <template v-if="overview">
          <span>有明确错因 <b>{{ withErrors }}</b> 人</span>
          <AppButton variant="ghost" size="small" @click="panel = 'students'">
            反复出错 {{ rail.length }} 人 <ChevronRight :size="14" aria-hidden="true" />
          </AppButton>
        </template>
      </div>
      <div v-if="overview" class="cause-overview__scope">
        <AppButton size="small" @click="panel = 'info'">
          <template #leading><Info :size="16" aria-hidden="true" /></template>统一口径说明
        </AppButton>
      </div>
    </div>
    <StatePanel
      v-if="errorText"
      kind="error"
      title="错因分析暂时无法读取"
      :description="errorText"
      retry-label="重新加载"
      @retry="load"
    />
    <StatePanel v-if="loading && !overview" kind="loading" title="正在读取错因分析" />
    <StatePanel v-else-if="overview && view === 'mechanisms' && !overview.categories.length" kind="empty"
      :title="scope ? '本班暂无可统计的失分步骤' : '本场暂无可统计的失分步骤'"
      description="按当前最终分统计。选填题的参考诱因只在作答分布中显示。">
      <template v-if="scope" #actions>
        <AppButton size="small" @click="scope = ''">查看全部班级</AppButton>
      </template>
    </StatePanel>
    <template v-else-if="overview">
      <CauseRanking v-if="view === 'mechanisms'" :categories="categories"
        :mechanism="location?.causeView === 'mechanisms' ? location.mechanism : ''"
        @inspect="inspect" @state="showState" @question="emit('openQuestion', $event)"
        @select="mechanism => emit('navigate', { causeView: 'mechanisms', mechanism })" />
      <CauseSteps v-else-if="view === 'steps'" :session-id="overview.session.id" :class-name="scope" :revision="revision"
        :step="location?.causeView === 'steps' ? location.step : ''"
        @select="step => emit('navigate', { causeView: 'steps', step })" @question="emit('openQuestion', $event)" />
      <section v-else class="mechanism-cross" aria-label="交叉分析">
        <div class="question-filter" role="group" aria-label="选择交叉维度">
          <button v-for="(label, key) in axes" :key="key" type="button" class="qchip"
            :aria-pressed="axis === key" @click="axis = key">{{ label }} × 机制</button>
        </div>
        <template v-if="axis === 'step'">
          <StatePanel v-if="failed" kind="error" title="交叉记录读取失败" retry-label="重试" @retry="retry++" />
          <StatePanel v-else-if="importSession" kind="empty" title="导入成绩暂无逐步作答记录" />
          <StatePanel v-else-if="!response" kind="loading" title="正在整理交叉记录" />
          <CauseMatrix v-else :key="JSON.stringify([sessionId, scope, revision])"
            :session-id="overview.session.id" :session-name="overview.session.name" :data="findings"
            :questions="questions" :reading="!!detailTarget" @detail="showDetail" @question="emit('openQuestion', $event)" />
        </template>
        <div v-else-if="highFrequency.length" class="mechanism-cross__rows">
          <button v-for="(row, index) in highFrequency" :key="index" type="button" @click="openCross(row, $event)">
            <span>{{ row.label }}</span><span>{{ row.mechanism }}</span>
            <b>{{ row.student_count }} 人</b><ChevronRight :size="16" aria-hidden="true" />
          </button>
        </div>
        <p v-else>当前范围暂无该维度的明确错因。</p>
      </section>
    </template>
    <template v-if="overview">
      <Sheet :open="panel !== null" @update:open="value => { if (!value) panel = null }">
        <SheetContent class="cause-panel" :aria-describedby="undefined">
          <SheetHeader>
            <SheetTitle>{{ panel === 'info' ? '统一口径说明' : panel === 'students' ? `反复出错的学生 · ${rail.length} 人` : current?.theme }}</SheetTitle>
          </SheetHeader>
          <div class="cause-panel__body">
            <template v-if="panel === 'info'">
              <p>14 项明确失误机制按当前最终分统计，沿用前错不重复计入。未作答或全部作废、未做完、仅有错答但过程原因未明作为三类作答状态单列，不进入机制排行、反复人数和交叉分析。</p>
              <p>本场跨题指同一学生在至少两道题出现同一机制。同册跨考指本场和同册以往考试都出现这一机制。反复人数取两者并集，每名学生只计一次。</p>
              <p>关键步骤按独立失分人数除以观测人数排序。观测包括独立失分和完成的学生。反复卡住指至少两道题在同一步独立失分。</p>
              <p>交叉表只统计能直接关联到同一关键步骤的明确机制。选填题参考诱因仅供讲评。</p>
            </template>
            <template v-else-if="panel === 'students'">
              <p class="cause-overview__warn">含学生姓名，请勿直接外发</p>
              <p v-if="rail.length" class="cause-overview__note">跨场反复的在前</p>
              <TransitionGroup name="fx-disclosure">
                <button
                  v-for="r in showAllRepeatStudents ? rail : rail.slice(0, 6)" :key="r.student_id"
                  type="button" class="cause-learner" @click="showDetail({ kind: 'student', studentId: r.student_id, themeKey: r.repeated[0]?.key }, $event)"
                >
                  <span class="cause-learner__meta">
                    <b class="app-action-label">{{ r.student_name }}</b>
                    <span>{{ classLabel(r.class_name) }}</span>
                    <span class="cause-learner__count">{{ r.repeated.length }} 项机制 · 跨题 {{ r.within_count }} 项 · 跨考 {{ r.cross_count }} 项</span>
                  </span>
                  <span v-for="t in r.repeated.slice(0, 2)" :key="t.key" class="cause-learner__theme">
                    <span>{{ t.theme }}<small v-if="t.earlier.length" class="cause-learner__history">以前也错</small></span>
                    <span v-if="t.question_ids.length" class="cause-learner__questions">
                      {{ t.question_ids.slice(0, 2).join('、') }}<template v-if="t.question_ids.length > 2"> ＋{{ t.question_ids.length - 2 }} 题</template>
                    </span>
                  </span>
                  <span v-if="r.repeated.length > 2" class="cause-learner__questions">另 {{ r.repeated.length - 2 }} 项机制</span>
                </button>
              </TransitionGroup>
              <p v-if="!rail.length" class="cause-overview__note">当前范围没有反复犯错的学生。</p>
              <AppButton v-if="rail.length > 6" variant="disclosure" size="small" :aria-expanded="showAllRepeatStudents" @click="showAllRepeatStudents = !showAllRepeatStudents">{{ showAllRepeatStudents ? '收起名单' : `查看其余 ${rail.length - 6} 人` }}</AppButton>
            </template>
            <template v-else-if="current">
              <p class="cause-overview__note">
                {{ current.category }} · 涉及 {{ current.student_count }} 人，反复 {{ current.repeat_count }} 人
                （本场多题 {{ current.within_count }} 人，跨场再错 {{ current.earlier_count }} 人，可重叠）
                <template v-if="current.earlier_only_count">。另有 {{ current.earlier_only_count }} 人以前错过、本场未再错。</template>
              </p>
              <div v-if="current.questions.length" class="question-filter" role="group" aria-label="按题目筛选错法和学生">
                <button type="button" class="qchip" :aria-pressed="!question" @click="question = ''">全部题目</button>
                <button v-for="q in current.questions" :key="q.question_id" type="button"
                  class="qchip" :aria-pressed="question === q.question_id" @click="question = q.question_id">
                  {{ q.question_id }} · {{ q.count }} 人
                </button>
              </div>
              <AppButton v-if="question" variant="preview" size="small" @click="showDetail({ kind: 'question', questionId: question }, $event)">
                查看 {{ question }} 全部错因与作答
              </AppButton>
              <AppButton v-if="question" size="small" @click="emit('openQuestion', question)">去试题诊断看这题</AppButton>
              <FindingExamples v-if="question && topicExamples.length" :key="question" :rows="topicExamples" />
              <h3>具体错法</h3>
              <p v-if="!reasons.length" class="cause-overview__note">暂无具体错法，可从下方名单查看作答。</p>
              <div v-for="m in reasons" :key="m.reason" class="cause-mani">
                <button type="button" class="cause-mani__reason" @click="showReason(current, m, $event)">
                  <QuestionHtmlBlock :text="m.reason" inline wrap />
                  <span>{{ m.student_count }} 人</span><ChevronRight :size="14" aria-hidden="true" />
                </button>
                <small v-if="!question">{{ m.questions.map(q => q.question_id).join('、') }}</small>
              </div>
              <h3>涉及学生 · {{ students.length }} 人</h3>
              <p class="cause-overview__warn">反复出错的学生在前。含学生姓名，请勿直接外发。</p>
              <div class="stu-line">
                <button v-for="s in showAllStudents ? students : students.slice(0, 8)" :key="s.student_id"
                  type="button" class="s" @click="showDetail({ kind: 'student', studentId: s.student_id, themeKey: current.key, questionId: question || undefined }, $event)">
                  {{ s.student_name }}
                  <span v-if="s.question_ids.length >= 2" class="badge repeat">本场 {{ s.question_ids.length }} 题</span>
                  <span v-if="s.earlier.length" class="badge cross">以前也错</span>
                </button>
              </div>
              <AppButton v-if="students.length > 8" variant="disclosure" size="small" :aria-expanded="showAllStudents"
                @click="showAllStudents = !showAllStudents">{{ showAllStudents ? '收起学生' : `查看其余 ${students.length - 8} 人` }}</AppButton>
            </template>
          </div>
        </SheetContent>
      </Sheet>
    </template>
    <CauseDetailDrawer v-if="overview" :session-id="overview.session.id" :session-name="overview.session.name" :themes="themes" :target="detailTarget" :class-name="scope" @close="detailTarget = null" @restore-focus="restoreDetailFocus" />

  </div>
</template>

<style src="../../styles/cause-analysis.css" scoped></style>
