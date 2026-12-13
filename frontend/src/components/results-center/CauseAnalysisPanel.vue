<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown, ChevronRight, Sparkles } from '@lucide/vue'
import TSelect from '../design-system/AppSelect.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import {
  getCauseOverview,
  setCauseTheme,
  type CauseOverview,
  type CauseTheme,
  type CauseThemeManifestation,
  type CauseThemeStudent,
} from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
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
const openTheme = ref<string | null>(null)
const detailTarget = ref<CauseDetailTarget | null>(null)
const expandedCategories = ref(new Set<string>())
const expandedStudents = ref(new Set<string>())
const showAllRepeatStudents = ref(false)
let detailOrigin: HTMLElement | null = null
const themeEdit = ref<{ reason: string; category: string; original: string; theme: string } | null>(null)
const themeEditError = ref('')
const themeEditLoading = ref(false)
let controller: AbortController | null = null

const themes = computed(() => (overview.value?.categories ?? []).flatMap((c) => c.themes))
const themesByKey = computed(() => new Map(themes.value.map((t) => [t.key, t])))

const isRepeated = (s: { question_ids: string[]; earlier: unknown[] }) => s.question_ids.length >= 2 || s.earlier.length > 0

// 右栏只列反复的主题；学生按跨场主题数、本场多题主题数排序（后端已排序）。
const rail = computed(() => (overview.value?.repeat_students ?? [])
  .map((s) => ({ ...s, repeated: s.themes.filter(isRepeated) }))
  .filter((s) => s.repeated.length))

const summaryHighlights = computed(() => {
  const h = overview.value?.highlights
  if (!h) return []
  const list: { label: string; theme: CauseTheme; count: number }[] = []
  for (const [label, key, countField] of [
    ['最普遍', h.most_common, 'student_count'],
    ['最多人反复', h.most_repeated, 'repeat_count'],
    ['跨场仍在犯', h.cross_exam, 'earlier_count'],
  ] as const) {
    const theme = key ? themesByKey.value.get(key) : undefined
    if (theme) list.push({ label, theme, count: theme[countField] })
  }
  return list
})

async function openSummaryTheme(theme: CauseTheme): Promise<void> {
  const buttonId = `cause-topic-${theme.key}`
  if (!document.getElementById(buttonId)) expandedCategories.value.add(theme.category)
  openTheme.value = theme.key
  await nextTick()
  const button = document.getElementById(buttonId)
  button?.focus({ preventScroll: true })
  button?.scrollIntoView({ block: 'nearest' })
}

function toggleIn(values: Set<string>, key: string): void {
  if (values.has(key)) values.delete(key)
  else values.add(key)
}
function visibleStudents(theme: CauseTheme): CauseThemeStudent[] {
  const students = [...theme.students].sort((a, b) => Number(isRepeated(b)) - Number(isRepeated(a)))
  return expandedStudents.value.has(theme.key) ? students : students.slice(0, 8)
}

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
    openTheme.value = null
    detailTarget.value = null
    themeEdit.value = null
    expandedCategories.value.clear()
    expandedStudents.value.clear()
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
    if (updated) await openSummaryTheme(updated)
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
        <AppHelpTooltip label="错因人数与反复统计口径">
          <p>人数为去重学生数。同一学生同一主题在本场至少 2 题出现，或本学期以前考试也错过，计为反复。两项可重叠。</p>
          <p>只含数学与单位错误、过程与表达缺项；不把失分归给错法。</p>
          <p>展开教学错因，点具体错因查看对应学生的错误表现和实际作答。</p>
        </AppHelpTooltip>
        <span v-if="overview?.categories.length" class="cause-overview__scope-count">
          有错因 {{ overview.students_with_errors }} 人
        </span>
      </div>
      <span class="cause-overview__warn">含学生姓名，请勿直接外发</span>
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
      <details v-if="quality?.groups" class="cause-quality panel">
        <summary>
          <strong>错因质量</strong>
          本场 {{ quality.groups }} 组，{{ quality.flagged_groups }} 组描述可改进（{{ flaggedRate(quality) }}）
          <span v-if="quality.previous && previousName">
            {{ previousName }} {{ quality.previous.flagged_groups }}/{{ quality.previous.groups }} 组（{{ flaggedRate(quality.previous) }}）
          </span>
        </summary>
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
      </details>
      <p v-if="!errorText && !loading && overview.themes_state.unmapped_patterns > 0" class="cause-overview__banner app-notice" data-testid="cause-unmapped">
        本场有 {{ overview.themes_state.unmapped_patterns }} 组错因待归类或更新，暂时保留原来的显示。点「AI 整理」可查看分批调用预估。
      </p>
      <div class="cause-overview__layout">
        <section class="panel cause-overview__main" aria-labelledby="cause-themes-title">
          <header class="cause-overview__section-head">
            <h2 id="cause-themes-title">按错因查看</h2><span>各类按涉及人数排序</span>
          </header>
          <div v-if="summaryHighlights.length" class="cause-highlights" role="group" aria-label="错因摘要">
            <button
              v-for="highlight in summaryHighlights" :key="highlight.label" type="button"
              class="cause-highlight" :class="{ 'is-current': openTheme === highlight.theme.key }"
              @click="openSummaryTheme(highlight.theme)"
            >
              <span class="cause-highlight__label">{{ highlight.label }}</span>
              <span class="cause-highlight__theme">{{ highlight.theme.theme }}</span>
              <span class="cause-highlight__count">{{ highlight.count }} 人</span>
              <ChevronRight :size="14" aria-hidden="true" />
            </button>
          </div>
          <div class="cause-categories">
          <section v-for="cat in overview.categories" :key="cat.category" class="cause-cat">
            <div class="cause-cat__head">
              <h3>{{ cat.category }}</h3>
              <small>{{ cat.themes.length }} 主题 · {{ cat.student_count }} 人</small>
              <AppButton v-if="cat.themes.length > 3" class="cause-cat__more" variant="disclosure" size="small"
                :aria-expanded="expandedCategories.has(cat.category)" @click="toggleIn(expandedCategories, cat.category)">
                {{ expandedCategories.has(cat.category) ? '收起' : `其余 ${cat.themes.length - 3} 个` }}
                <span class="sr-only">{{ cat.category }}主题</span>
              </AppButton>
            </div>
            <div class="cause-theme__row cause-theme__columns" aria-hidden="true">
              <div class="cause-theme__fields">
                <span class="cause-theme__column-name">教学错因</span>
                <span class="cause-theme__number">涉及</span>
                <span class="cause-theme__number">反复</span>
              </div>
              <span>题号</span>
            </div>
            <TransitionGroup name="fx-disclosure">
              <div v-for="t in expandedCategories.has(cat.category) ? cat.themes : cat.themes.slice(0, 3)" :key="t.key" class="cause-theme" :class="{ 'is-open': openTheme === t.key }">
                <div class="cause-theme__row">
                  <button
                    :id="`cause-topic-${t.key}`" type="button"
                    class="cause-theme__fields cause-theme__top app-disclosure app-disclosure--row"
                    :aria-expanded="openTheme === t.key" :aria-controls="`cause-theme-${t.key}`"
                    @click="openTheme = openTheme === t.key ? null : t.key"
                  >
                    <span class="cause-theme__label">
                      <component :is="openTheme === t.key ? ChevronDown : ChevronRight" :size="15" aria-hidden="true" />
                      <span class="cause-theme__name">
                        {{ t.theme }}<span v-if="t.earlier_count" class="cause-theme__history">以前也错</span>
                      </span>
                    </span>
                    <span class="cause-theme__number"><span class="sr-only">涉及</span>{{ t.student_count }} 人</span>
                    <span v-if="t.repeat_count" class="cause-theme__number cause-theme__repeat">
                      <span class="sr-only">反复</span>{{ t.repeat_count }} 人
                    </span>
                  </button>
                  <div class="cause-theme__questions" role="group" aria-label="涉及题目">
                    <button v-for="q in t.questions.slice(0, 3)" :key="q.question_id" type="button" class="qchip" :aria-label="`查看 ${q.question_id} 的错因与作答`" @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button>
                    <button
                      v-if="t.questions.length > 3" type="button" class="qchip qchip--more"
                      :aria-expanded="openTheme === t.key" :aria-controls="`cause-theme-${t.key}`"
                      @click="openTheme = openTheme === t.key ? null : t.key"
                    >+{{ t.questions.length - 3 }} 题</button>
                  </div>
                </div>
                <Transition name="fx-disclosure">
                  <div v-if="openTheme === t.key" :id="`cause-theme-${t.key}`" class="cause-theme__detail">
                    <p class="cause-overview__note">
                      反复 {{ t.repeat_count }} 人（本场多题 {{ t.within_count }} · 以前也错 {{ t.earlier_count }}，可重叠）<template v-if="t.earlier_only_count">；另有 {{ t.earlier_only_count }} 人以前错过、本场未再错</template>
                    </p>
                    <h4 v-if="t.manifestations.length" class="cause-theme__detail-title">具体错因 · 选择后查看学生和作答</h4>
                    <div v-for="m in t.manifestations" :key="m.reason" class="cause-mani">
                      <button type="button" class="cause-mani__reason" @click="showReason(t, m, $event)">
                        <QuestionHtmlBlock :text="m.reason" inline wrap />
                        <span>{{ m.student_count }} 人</span><ChevronRight :size="14" aria-hidden="true" />
                      </button>
                      <small>{{ m.questions.map(q => q.question_id).join('、') }}</small>
                      <AppButton v-for="name in m.original_reasons ?? [m.reason]" :key="name" type="button" variant="ghost"
                        size="small" @click="openThemeEdit(name, t)">{{ (m.original_reasons?.length ?? 0) > 1 ? '调整「' + name + '」' : '改主题' }}</AppButton>
                    </div>
                    <div v-if="t.questions.length > 3" class="cause-theme__all-questions"><span>其余题目</span><button v-for="q in t.questions.slice(3)" :key="q.question_id" type="button" class="qchip" @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button></div>
                    <div class="cause-overview__note">涉及学生 · {{ t.students.length }} 人（反复的在前）</div>
                    <TransitionGroup name="fx-disclosure" tag="div" class="stu-line">
                      <button
                        v-for="s in visibleStudents(t)"
                        :key="s.student_id" type="button" class="s" :class="{ rp: s.question_ids.length >= 2, xr: s.earlier.length }"
                        @click="showDetail({ kind: 'student', studentId: s.student_id, themeKey: t.key }, $event)"
                      >
                        {{ s.student_name }}
                        <span v-if="s.question_ids.length >= 2" class="badge repeat">本场 {{ s.question_ids.length }} 题</span>
                        <span v-if="s.earlier.length" class="badge cross">以前也错</span>
                      </button>
                    </TransitionGroup>
                    <AppButton v-if="t.students.length > 8" variant="disclosure" size="small" :aria-expanded="expandedStudents.has(t.key)" @click="toggleIn(expandedStudents, t.key)">{{ expandedStudents.has(t.key) ? '收起学生' : `查看其余 ${t.students.length - 8} 人` }}</AppButton>
                  </div>
                </Transition>
              </div>
            </TransitionGroup>
          </section>
          </div>
        </section>
        <aside class="panel cause-overview__rail" aria-labelledby="cause-learner-title">
          <header class="cause-overview__section-head">
            <h2 id="cause-learner-title">反复犯错的学生</h2><span>{{ rail.length }} 人</span>
          </header>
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
        </aside>
      </div>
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
