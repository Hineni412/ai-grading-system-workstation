<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronRight, Info, Sparkles } from '@lucide/vue'
import TSelect from '../design-system/AppSelect.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import {
  getCauseOverview,
  setCauseTheme,
  type CauseOverview,
  type CauseTheme,
  type CauseThemeManifestation,
} from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import CauseRanking from './CauseRanking.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'

const props = defineProps<{ sessionId: number | null; revision?: number }>()
const emit = defineEmits<{ previewPipeline: [] }>()

const overview = ref<CauseOverview | null>(null)
const quality = computed(() => overview.value?.quality)
const previousName = computed(() => overview.value?.earlier_sessions
  .find((s) => s.id === quality.value?.previous?.session_id)?.name)

function flaggedRate(counts: { groups: number; flagged_groups: number }): string {
  return counts.groups ? (counts.flagged_groups * 100 / counts.groups).toFixed(1) + '%' : '—'
}

function issueText(item: { generic_groups: number; weak_detail_groups: number; possible_reserve_groups: number }): string {
  return [
    item.generic_groups && `名称笼统 ${item.generic_groups} 组`,
    item.weak_detail_groups && `表现待补 ${item.weak_detail_groups} 组`,
    item.possible_reserve_groups && `可能匹配备选 ${item.possible_reserve_groups} 组`,
  ].filter(Boolean).join(' · ')
}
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
const themeEdit = ref<{ reason: string; category: string; original: string; theme: string } | null>(null)
const themeEditError = ref('')
const themeEditLoading = ref(false)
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

const themeOptions = computed(() => {
  const edit = themeEdit.value
  if (!edit) return []
  return [...new Set(themes.value.filter((t) => t.category === edit.category).map((t) => t.theme))]
})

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
    themeEdit.value = null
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
function openThemeEdit(reason: string, current: CauseTheme): void {
  themeEdit.value = { reason, category: current.category, original: current.theme, theme: '' }
  themeEditError.value = ''
}
async function saveThemeEdit(): Promise<void> {
  const edit = themeEdit.value
  if (!edit || props.sessionId === null || themeEditLoading.value) return
  const theme = edit.theme.trim()
  if (!theme || theme.length > 20) { themeEditError.value = '主题名需为 1–20 个字'; return }
  themeEditLoading.value = true
  themeEditError.value = ''
  try {
    await setCauseTheme(props.sessionId, edit.reason, theme)
    if (themeEdit.value !== edit) return
    themeEdit.value = null
    await load()
    const updated = themes.value.find(t => t.theme === theme && t.category === edit.category)
    if (updated) {
      ranking.value?.reveal(updated)
      inspect(updated)
    }
  } catch (err) {
    if (themeEdit.value === edit) themeEditError.value = err instanceof Error ? err.message : '保存失败'
  } finally {
    themeEditLoading.value = false
  }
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
        <button v-if="!errorText && !loading && overview.themes_state.unmapped_patterns"
          type="button" class="pending" data-testid="cause-unmapped" @click="emit('previewPipeline')">
          {{ overview.themes_state.unmapped_patterns }} 组待整理 <ChevronRight :size="14" aria-hidden="true" />
        </button>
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
      :title="errorText || loading ? '上次读取的内容没有错因' : scope ? '本班没有已整理的错因' : '本场还没有整理错因'"
      :description="errorText || loading ? undefined : '先核对本场整理范围和预计用量，确认后才会开始整理。'">
      <template v-if="!errorText && !loading" #actions>
        <AppButton v-if="scope" size="small" @click="scope = ''">查看全部班级</AppButton>
        <AppButton size="small" @click="emit('previewPipeline')">
          <template #leading><Sparkles :size="15" aria-hidden="true" /></template>AI 整理
        </AppButton>
      </template>
    </StatePanel>
    <template v-else-if="overview">
      <CauseRanking ref="ranking" :categories="overview.categories" @inspect="inspect" />
      <Sheet :open="panel !== null" @update:open="value => { if (!value) panel = null }">
        <SheetContent class="cause-panel" :aria-describedby="undefined">
          <SheetHeader>
            <SheetTitle>{{ panel === 'info' ? '数据说明' : panel === 'students' ? `反复出错的学生 · ${rail.length} 人` : current?.theme }}</SheetTitle>
          </SheetHeader>
          <div class="cause-panel__body">
            <template v-if="panel === 'info'">
              <p>人数按每项去重。同一学生在本场至少两道题出现同一错因，或在同册以前的考试也出现过这一错因，就计为反复。两种情况都有只算一人。</p>
              <p>只统计数学与单位错误、过程与表达缺项。每题人数可能重叠，失分不分摊给错法。</p>
              <p v-if="overview.themes_state.unmapped_patterns">
                本场有 {{ overview.themes_state.unmapped_patterns }} 组错因待归类或更新。当前沿用原归类，点「AI 整理」可查看调用预估。
              </p>
              <section v-if="quality?.groups" class="cause-quality panel">
                <div>
                  <strong>错因质量</strong>
                  本场 {{ quality.groups }} 组，{{ quality.flagged_groups }} 组描述可改进（{{ flaggedRate(quality) }}）
                  <span v-if="quality.previous && previousName">
                    {{ previousName }} {{ quality.previous.flagged_groups }}/{{ quality.previous.groups }} 组（{{ flaggedRate(quality.previous) }}）
                  </span>
                </div>
                <div class="cause-quality__body">
                  <div class="cause-quality__counts">
                    <span>名称笼统 <b>{{ quality.generic_groups }} 组</b></span>
                    <span>具体表现待补 <b>{{ quality.weak_detail_groups }} 组</b></span>
                    <span>已用标准词 <b>{{ quality.standard_groups }} 组</b></span>
                    <span>已归入备选 <b>{{ quality.reserve_groups }} 组</b></span>
                  </div>
                  <p v-if="quality.graded_summaries">对应的 {{ quality.graded_summaries }} 条批改摘要中，有 {{ quality.generic_summaries }} 条只写了“计算错误”等笼统说法。</p>
                  <p>同一小问、同一大类下的同名错因计一组。名称笼统，或具体表现缺失、笼统、重复名称时提醒，同组只计一次。提示不影响判分和报告。</p>
                  <p v-if="quality.previous && previousName">对照同册中当前所选学生最近一次有错因记录的考试。题目和参与学生可能不同。</p>
                  <ul v-if="quality.questions.length" class="cause-quality__questions">
                    <li v-for="q in quality.questions" :key="q.question_id">
                      <button type="button" class="qchip" :aria-label="`查看 ${q.question_id} 的错因与作答`"
                        @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button>
                      {{ issueText(q) }}
                    </li>
                  </ul>
                  <p v-if="quality.questions.some((q) => q.possible_reserve_groups)">可能匹配的备选来自同册以往考试，待核对后才计入备选证据。</p>
                </div>
              </section>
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
                    <span class="cause-learner__count">{{ r.repeated.length }} 个主题<template v-if="r.cross_count"> · {{ r.cross_count }} 个跨场</template></span>
                  </span>
                  <span v-for="t in r.repeated.slice(0, 2)" :key="t.key" class="cause-learner__theme">
                    <span>{{ t.theme }}<small v-if="t.earlier.length" class="cause-learner__history">以前也错</small></span>
                    <span v-if="t.question_ids.length" class="cause-learner__questions">
                      {{ t.question_ids.slice(0, 2).join('、') }}<template v-if="t.question_ids.length > 2"> ＋{{ t.question_ids.length - 2 }} 题</template>
                    </span>
                  </span>
                  <span v-if="r.repeated.length > 2" class="cause-learner__questions">另 {{ r.repeated.length - 2 }} 个主题</span>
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
                <AppButton v-for="name in m.original_reasons ?? [m.reason]" :key="name" variant="ghost"
                  size="small" @click="openThemeEdit(name, current)">{{ (m.original_reasons?.length ?? 0) > 1 ? '调整「' + name + '」' : '改主题' }}</AppButton>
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

    <AppDialog :open="themeEdit !== null" title="调整错因主题" :dismissible="!themeEditLoading" @update:open="value => { if (!value) themeEdit = null }">
      <template v-if="themeEdit">
      <p class="cause-overview__note">当前主题为「{{ themeEdit.original }}」，所属大类为「{{ themeEdit.category }}」。</p>
      <p class="cause-overview__note">本场原错因「<QuestionHtmlBlock :text="themeEdit.reason" inline wrap />」下的所有表现都会随之调整。</p>
      <label class="cause-edit-field"><span>已有主题</span><TSelect v-select-input class="app-select"
        :value="themeOptions.includes(themeEdit.theme) ? themeEdit.theme : ''" :disabled="themeEditLoading"
        :options="[{ value: '', label: '同类已有主题', title: '选择同一大类的已有主题' }, ...themeOptions.map(t => ({ value: t, label: t }))]"
        @change="value => { if (themeEdit && typeof value === 'string') themeEdit.theme = value }" /></label>
      <label class="cause-edit-field"><span>主题名称</span><input v-model="themeEdit.theme" class="app-input" maxlength="20" :disabled="themeEditLoading" placeholder="选择已有主题，或输入新名称（1–20 字）"></label>
      <p v-if="themeEditError" class="cause-overview__error" role="alert">{{ themeEditError }}</p>
      </template>
      <template #footer>
        <AppButton :disabled="themeEditLoading" @click="themeEdit = null">取消</AppButton>
        <AppButton variant="primary" :disabled="!themeEdit?.theme.trim()" :loading="themeEditLoading" loading-label="正在保存" @click="saveThemeEdit">保存</AppButton>
      </template>
    </AppDialog>
  </div>
</template>

<style src="../../styles/cause-analysis.css" scoped></style>
