<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown, ChevronRight } from '@lucide/vue'
import TSelect from '../design-system/AppSelect.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import {
  getCauseOverview,
  setCauseTheme,
  type CauseOverview,
  type CauseTheme,
  type CauseThemeStudent,
} from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'

const props = defineProps<{ sessionId: number | null; revision?: number }>()

const overview = ref<CauseOverview | null>(null)
const loading = ref(false)
const errorText = ref('')
const scope = ref('')
const openTheme = ref<string | null>(null)
const detailTarget = ref<CauseDetailTarget | null>(null)
const expandedCategories = ref(new Set<string>())
const expandedStudents = ref(new Set<string>())
const showAllRepeatStudents = ref(false)
let detailOrigin: HTMLElement | null = null
const themeEdit = ref<{ reason: string; category: string; theme: string } | null>(null)
const themeEditError = ref('')
const themeEditLoading = ref(false)
let controller: AbortController | null = null

const themes = computed(() => (overview.value?.categories ?? []).flatMap((c) => c.themes))
const themesByKey = computed(() => new Map(themes.value.map((t) => [t.key, t])))
const maxThemeCount = computed(() => Math.max(1, ...themes.value.map((t) => t.student_count)))

const isRepeated = (s: { question_ids: string[]; earlier: unknown[] }) => s.question_ids.length >= 2 || s.earlier.length > 0

// 右栏只列反复的主题；学生按跨场主题数、本场多题主题数排序（后端已排序）。
const rail = computed(() => (overview.value?.repeat_students ?? [])
  .map((s) => ({ ...s, repeated: s.themes.filter(isRepeated) }))
  .filter((s) => s.repeated.length))

const cards = computed(() => {
  const h = overview.value?.highlights
  if (!h) return []
  const list: { label: string; theme: CauseTheme }[] = []
  for (const [label, key] of [['最普遍', h.most_common], ['最多人反复', h.most_repeated], ['跨场仍在犯', h.cross_exam]] as const) {
    const theme = key ? themesByKey.value.get(key) : undefined
    if (theme) list.push({ label, theme })
  }
  return list
})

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
    if (!current.signal.aborted) overview.value = loaded
  } catch (err) {
    if (!current.signal.aborted) errorText.value = err instanceof Error ? err.message : '读取错因分析失败'
  } finally {
    if (controller === current) loading.value = false
  }
}
watch([() => props.sessionId, scope, () => props.revision], ([sessionId, className], [previousSession, previousClass]) => {
  const newScope = sessionId !== previousSession || className !== previousClass
  if (newScope) {
    overview.value = null
    openTheme.value = null
    detailTarget.value = null
    themeEdit.value = null
    expandedCategories.value.clear()
    expandedStudents.value.clear()
    showAllRepeatStudents.value = false
  }
  void load()
}, { immediate: true })
onBeforeUnmount(() => controller?.abort())

function showDetail(target: CauseDetailTarget, event: Event): void {
  detailOrigin = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  detailTarget.value = target
}
function restoreDetailFocus(): void {
  detailOrigin?.focus({ preventScroll: true })
}
function openThemeEdit(reason: string, category: string): void {
  themeEdit.value = { reason, category, theme: '' }
  themeEditError.value = ''
}
async function saveThemeEdit(): Promise<void> {
  const edit = themeEdit.value
  if (!edit || props.sessionId === null) return
  const theme = edit.theme.trim()
  if (!theme || theme.length > 20) { themeEditError.value = '主题名需为 1–20 个字'; return }
  themeEditLoading.value = true
  themeEditError.value = ''
  try {
    await setCauseTheme(props.sessionId, edit.reason, theme)
    themeEdit.value = null
    await load()
  } catch (err) {
    themeEditError.value = err instanceof Error ? err.message : '保存失败'
  } finally {
    themeEditLoading.value = false
  }
}
</script>

<template>
  <div class="cause-overview">
    <div class="cause-overview__toolbar">
      <div class="cause-overview__scope">
        <AppClassFilter :model-value="scope" :classes="overview?.class_names ?? []" all-value=""
          aria-label="错因分析班级" @update:model-value="scope = $event ?? ''" />
        <AppHelpTooltip label="错因人数与反复统计口径">
          <p>人数为去重学生数。同一学生同一主题在本场至少 2 题出现，或本学期以前考试也错过，计为反复。两项可重叠。</p>
          <p>只含数学与单位错误、过程与表达缺项；不把失分归给错法。</p>
          <p>点主题展开具体表现，点题号或学生在侧边栏查看详情。</p>
        </AppHelpTooltip>
      </div>
      <span class="cause-overview__warn">含学生姓名，请勿直接外发</span>
    </div>
    <p class="cause-overview__caption">按涉及人数排序</p>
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
      :title="errorText || loading ? '上次读取的内容没有错因' : '本场还没有整理错因'"
      :description="errorText || loading ? undefined : '点页面顶部「AI 整理」。'" />
    <template v-else-if="overview">
      <p v-if="!errorText && !loading && overview.themes_state.unmapped_patterns > 0" class="cause-overview__banner app-notice" data-testid="cause-unmapped">
        本场有 {{ overview.themes_state.unmapped_patterns }} 条错法尚未归成主题，暂按原名称显示；点页面顶部「AI 整理」可归类（约 1 次小请求）。
      </p>
      <div class="cause-overview__cards">
        <div v-for="card in cards" :key="card.label" class="cause-card">
          <div class="cause-card__k">{{ card.label }}</div>
          <h3>{{ card.theme.theme }} <span class="badge cat">{{ card.theme.category }}</span></h3>
          <div class="cause-card__n">
            {{ card.label === '跨场仍在犯' ? `以前也错 ${card.theme.earlier_count}` : card.theme.student_count }}<small> 人 / {{ overview.students_with_errors }} 人有错因</small>
          </div>
          <div>
            <button v-for="q in card.theme.questions.slice(0, 4)" :key="q.question_id" type="button" class="qchip" :aria-label="`查看 ${q.question_id} 的错因与作答`" @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button>
            <AppButton :aria-expanded="openTheme === card.theme.key" v-if="card.theme.questions.length > 4" variant="disclosure" size="small" @click="expandedCategories.add(card.theme.category); openTheme = card.theme.key">另 {{ card.theme.questions.length - 4 }} 题</AppButton>
            <span class="badge repeat">反复 {{ card.theme.repeat_count }} 人</span>
          </div>
          <p>代表表现：<QuestionHtmlBlock :text="card.theme.manifestations[0]?.reason ?? card.theme.theme" inline wrap /></p>
        </div>
      </div>
      <div class="cause-overview__layout">
        <section class="panel cause-overview__main">
          <header class="cause-overview__section-head"><h2 class="cause-overview__exam">按错因查看</h2><span>每类先显示前 3 个主题</span></header>
          <div v-for="cat in overview.categories" :key="cat.category" class="cause-cat">
            <div class="cause-cat__head"><h3>{{ cat.category }}</h3>
              <small>{{ cat.themes.length }} 主题 · {{ cat.student_count }} 人</small>
            </div>
            <TransitionGroup name="fx-disclosure">
              <div v-for="t in expandedCategories.has(cat.category) ? cat.themes : cat.themes.slice(0, 3)" :key="t.key" class="cause-theme" :class="{ 'is-open': openTheme === t.key }">
                <div class="cause-theme__row">
                  <button type="button" class="cause-theme__top app-disclosure app-disclosure--row" :aria-expanded="openTheme === t.key" :aria-controls="`cause-theme-${t.key}`" @click="openTheme = openTheme === t.key ? null : t.key">
                    <component :is="openTheme === t.key ? ChevronDown : ChevronRight" :size="15" aria-hidden="true" />
                    <span class="name">{{ t.theme }}</span>
                    <span class="cause-theme__count">{{ t.student_count }} 人</span>
                    <span class="bar" aria-hidden="true"><i :style="{ width: `${Math.round(t.student_count / maxThemeCount * 100)}%` }"></i></span>
                    <span v-if="t.repeat_count" class="badge repeat">反复 {{ t.repeat_count }} 人</span>
                    <span v-if="t.earlier_count" class="cause-theme__history">以前也错</span>
                  </button>
                  <div class="cause-theme__questions" aria-label="涉及题目">
                    <button v-for="q in t.questions.slice(0, 3)" :key="q.question_id" type="button" class="qchip" :aria-label="`查看 ${q.question_id} 的错因与作答`" @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button>
                    <AppButton v-if="t.questions.length > 3" variant="disclosure" size="small" :aria-expanded="openTheme === t.key" @click="openTheme = openTheme === t.key ? null : t.key">+{{ t.questions.length - 3 }} 题</AppButton>
                  </div>
                </div>
                <Transition name="fx-disclosure">
                  <div v-if="openTheme === t.key" :id="`cause-theme-${t.key}`" class="cause-theme__detail">
                    <p class="cause-overview__note">
                      反复 {{ t.repeat_count }} 人（本场多题 {{ t.within_count }} · 以前也错 {{ t.earlier_count }}，可重叠）<template v-if="t.earlier_only_count">；另有 {{ t.earlier_only_count }} 人以前错过、本场未再错</template>
                    </p>
                    <div v-for="m in t.manifestations" :key="m.reason" class="cause-mani">
                      <span class="cause-mani__reason">
                        <span class="cause-mani__label">具体表现</span><QuestionHtmlBlock :text="m.reason" inline wrap />
                      </span>
                      <small>{{ m.questions.map(q => `${q.question_id} · ${q.count} 人`).join('，') }}</small>
                      <AppButton type="button" variant="ghost" size="small" @click="openThemeEdit(m.reason, t.category)">改主题</AppButton>
                    </div>
                    <div v-if="t.questions.length > 3" class="cause-theme__all-questions"><span>涉及题目</span><button v-for="q in t.questions" :key="q.question_id" type="button" class="qchip" @click="showDetail({ kind: 'question', questionId: q.question_id }, $event)">{{ q.question_id }}</button></div>
                    <div class="cause-overview__note">涉及学生 · {{ t.students.length }} 人（反复的在前）</div>
                    <TransitionGroup name="fx-disclosure" tag="div" class="stu-line">
                      <button
                        v-for="s in visibleStudents(t)"
                        :key="s.student_id" type="button" class="s" :class="{ rp: s.question_ids.length >= 2, xr: s.earlier.length }"
                        @click="showDetail({ kind: 'student', studentId: s.student_id }, $event)"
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
            <AppButton v-if="cat.themes.length > 3" class="cause-cat__more" variant="disclosure" size="small" :aria-expanded="expandedCategories.has(cat.category)" @click="toggleIn(expandedCategories, cat.category)">{{ expandedCategories.has(cat.category) ? '收起主题' : `展开其余 ${cat.themes.length - 3} 个主题` }}</AppButton>
          </div>
        </section>
        <aside class="panel cause-overview__rail">
          <h3>反复犯错的学生 <span>{{ rail.length }} 人</span></h3>
          <p class="cause-overview__note">跨场反复的在前 · 点姓名查看记录</p>
          <TransitionGroup name="fx-disclosure">
            <button v-for="r in showAllRepeatStudents ? rail : rail.slice(0, 6)" :key="r.student_id" type="button" class="stu" @click="showDetail({ kind: 'student', studentId: r.student_id }, $event)">
              <b class="app-action-label">{{ r.student_name }}</b><small> · {{ classLabel(r.class_name) }} · {{ r.repeated.length }} 个主题反复{{ r.cross_count ? `（${r.cross_count} 个跨场）` : '' }}</small>
              <span class="th"><span v-for="t in r.repeated.slice(0, 2)" :key="t.key">{{ t.theme }}{{ t.earlier.length ? ' · 以前也错' : '' }}</span><span v-if="r.repeated.length > 2">另 {{ r.repeated.length - 2 }} 个主题</span></span>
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
      <p class="cause-overview__note">具体表现：<QuestionHtmlBlock :text="themeEdit.reason" inline wrap /></p>
      <label class="cause-edit-field"><span>已有主题</span><TSelect v-select-input class="app-select" v-model="themeEdit.theme" :disabled="themeEditLoading" :options="[{ value: '', label: '同类已有主题', title: '选择同一大类的已有主题' }, ...themeOptions.map(t => ({ value: t, label: t }))]" /></label>
      <label class="cause-edit-field"><span>主题名称</span><input v-model="themeEdit.theme" class="app-input" maxlength="20" :disabled="themeEditLoading" placeholder="选择已有主题，或输入新名称（1–20 字）"></label>
      <p v-if="themeEditError" class="cause-overview__error" role="alert">{{ themeEditError }}</p>
      </template>
      <template #footer><AppButton variant="ghost" :disabled="themeEditLoading" @click="themeEdit = null">取消</AppButton><AppButton variant="primary" :loading="themeEditLoading" @click="saveThemeEdit">保存</AppButton></template>
    </AppDialog>
  </div>
</template>

<style src="../../styles/cause-analysis.css" scoped></style>
