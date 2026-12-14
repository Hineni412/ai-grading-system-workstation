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

const props = defineProps<{ sessionId: number | null; revision?: number }>()
defineEmits<{ previewPipeline: [] }>()

const overview = ref<CauseOverview | null>(null)
const loading = ref(false)
const errorText = ref('')
const scope = ref('')
const classNames = ref<string[]>([])
const ranking = ref<InstanceType<typeof CauseRanking>>()
const panel = ref<'info' | 'students' | 'topic' | null>(null)
const topicKey = ref('')
const question = ref('')
const showAllStudents = ref(false)
const detailTarget = ref<CauseDetailTarget | null>(null)
const showAllRepeatStudents = ref(false)
let detailOrigin: HTMLElement | null = null
let controller: AbortController | null = null

const themes = computed(() => (overview.value?.categories ?? []).flatMap((c) => c.themes))
const current = computed(() => themes.value.find(t => t.key === topicKey.value))
const isRepeated = (s: { question_ids: string[]; earlier: unknown[] }) => s.question_ids.length >= 2 || s.earlier.length > 0
const rail = computed(() => (overview.value?.repeat_students ?? [])
  .map(s => ({ ...s, repeated: s.themes.filter(isRepeated) }))
  .filter(s => s.repeated.length))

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
const available = computed(() => (Object.keys(axes) as MechanismCross['axis'][])
  .filter(key => overview.value?.crosses?.some(c => c.axis === key)))
const selected = computed(() => available.value.includes(axis.value) ? axis.value : available.value[0])
const highFrequency = computed(() => overview.value?.crosses?.filter(c => c.axis === selected.value) ?? [])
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
watch([() => props.sessionId, scope, () => props.revision], ([sessionId, className], [previousSession, previousClass]) => {
  const newScope = sessionId !== previousSession || className !== previousClass
  if (sessionId !== previousSession) {
    classNames.value = []
    scope.value = ''
  }
  if (newScope) {
    overview.value = null
    panel.value = null
    topicKey.value = ''
    question.value = ''
    detailTarget.value = null
    detailOrigin = null
    showAllRepeatStudents.value = false
  }
  if (className === scope.value) void load()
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
      <div class="cause-overview__scope">
        <AppClassFilter :model-value="scope" :classes="classNames" all-value=""
          aria-label="错因分析班级" @update:model-value="scope = $event ?? ''" />
        <template v-if="overview?.categories.length">
          <span>有错因 <b>{{ overview.students_with_errors }}</b> 人</span>
          <AppButton variant="ghost" size="small" @click="panel = 'students'">
            反复出错 {{ rail.length }} 人 <ChevronRight :size="14" aria-hidden="true" />
          </AppButton>
        </template>
      </div>
      <div v-if="overview?.categories.length" class="cause-overview__scope">
        <AppButton size="small" @click="panel = 'info'">
          <template #leading><Info :size="16" aria-hidden="true" /></template>数据说明
        </AppButton>
      </div>
    </div>
    <StatePanel
      v-if="errorText"
      kind="error"
      :title="overview ? '错因分析刷新失败' : '错因分析暂时无法读取'"
      :description="overview ? '仍显示上次读取的内容。' : errorText"
      :detail="overview ? errorText : undefined"
      retry-label="重新加载"
      @retry="load"
    />
    <StatePanel v-if="loading && !overview" kind="loading" title="正在读取错因分析" />
    <StatePanel v-else-if="overview && !overview.categories.length" kind="empty"
      :title="scope ? '本班暂无可统计的失分步骤' : '本场暂无可统计的失分步骤'"
      description="按当前最终分统计。选填题的参考诱因只在作答分布中显示。">
      <template v-if="scope" #actions>
        <AppButton size="small" @click="scope = ''">查看全部班级</AppButton>
      </template>
    </StatePanel>
    <template v-else-if="overview">
      <CauseRanking ref="ranking" :categories="overview.categories" @inspect="inspect" />
      <section v-if="available.length" class="mechanism-cross" aria-label="高频交叉">
        <div class="cause-overview__toolbar">
          <h2>高频交叉</h2>
          <div class="question-filter" role="group" aria-label="选择交叉维度">
            <button v-for="key in available" :key="key" type="button" class="qchip"
              :aria-pressed="selected === key" @click="axis = key">{{ axes[key] }} × 机制</button>
          </div>
        </div>
        <div class="mechanism-cross__rows">
          <button v-for="(row, index) in highFrequency" :key="index" type="button" @click="openCross(row, $event)">
            <span>{{ row.label }}</span><span>{{ row.mechanism }}</span>
            <b>{{ row.student_count }} 人</b><ChevronRight :size="16" aria-hidden="true" />
          </button>
        </div>
      </section>
      <Sheet :open="panel !== null" @update:open="value => { if (!value) panel = null }">
        <SheetContent class="cause-panel" :aria-describedby="undefined">
          <SheetHeader>
            <SheetTitle>{{ panel === 'info' ? '数据说明' : panel === 'students' ? `反复出错的学生 · ${rail.length} 人` : current?.theme }}</SheetTitle>
          </SheetHeader>
          <div class="cause-panel__body">
            <template v-if="panel === 'info'">
              <p>人数按每项去重。同一学生在本场至少两道题出现同一错因，或在同册以前的考试也出现过这一错因，就计为反复。两种情况都有只算一人。</p>
              <p>固定 17 项失误机制，按最终分统计。沿用前错的步骤不重复计算。未作答和原因未明单独显示，不计入四维错因光谱。</p>
              <p>点击高频交叉中的任意一行可查看涉及学生、具体表现和原卷。选填题的参考诱因仅供讲评。</p>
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
                    <span class="cause-learner__count">{{ r.repeated.length }} 项机制<template v-if="r.cross_count"> · {{ r.cross_count }} 个跨场</template></span>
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
