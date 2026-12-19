<script setup lang="ts">
import { causeRead } from './entry-reads'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ArrowDown, ArrowUp, ChevronDown, CircleHelp, Search, Table2 } from '@lucide/vue'
import { causeApi, cohorts, type Attempt, type Cohort, type Context, type Lens, type Missing, type Selection } from '../../api/cause-analysis'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'
import CauseFocus from './CauseFocus.vue'
import CauseHistory from './CauseHistory.vue'
import CauseExtras from './CauseExtras.vue'
import { unique, textQuery, byQuestion, useCauseRead, historical, unavailable,
  displayName, readable, type CauseWorkspace } from './cause-workspace'
import type { CauseLink } from './results-navigation'
import '../../styles/cause-workspace.css'

const props = defineProps<{
  sessionId: number | null; revision?: number; className?: string; location?: CauseLink; importSession?: boolean
}>()
const emit = defineEmits<{
  previewPipeline: []; 'update:className': [value: string]; navigate: [location: CauseLink]; openQuestion: [questionId: string]
}>()
const workspace = defineModel<CauseWorkspace>('workspace')
const restored = workspace.value?.session === props.sessionId && workspace.value?.revision === props.revision
  ? workspace.value : undefined
let restoreFocus = !!restored
const limit = ref(restored?.limit ?? 3)
const axis = ref<Lens>('skill')
const skilled = computed(() => axis.value === 'skill')
const scope = computed(() => props.className || '')
const target = ref('')
const search = ref('')
const filter = ref<Cohort>('all')
const sort = ref<Cohort>('all')
const descending = ref(true)
const drill = ref('')
const expanded = ref(false)
const pastOpen = ref(restored?.pastOpen ?? false)
const question = ref('')
const extra = ref<'help' | 'links' | 'missing' | 'methods'>()
const sheet = shallowRef<CauseDetailTarget | null>(null)
const image = ref('')
const paperExam = ref(0)
const paperName = ref('')
const list = ref<HTMLElement>()
const versions = restored?.versions ?? new Map<string, string>()
const ctx = computed<Context>(() => ({ session: props.sessionId || 0, className: scope.value, limit: limit.value }))
const { value: data, busy, error, reload } = useCauseRead(() => {
  const context = ctx.value
  void props.revision
  if (context.session) return signal => causeRead.read(signal, context)
})
watch(data, snapshot => {
  if (!snapshot) return
  const previous = versions.get(scope.value)
  versions.set(scope.value, snapshot.current_revision)
  if (restored && restoreFocus && previous === snapshot.current_revision && axis.value === restored.axis
      && (!target.value || target.value === restored.key)) {
    target.value = restored.key
    const row = snapshot[axis.value].find(r => r.key === target.value)
    expanded.value = restored.expanded
    if (row && (!restored.question || row.cells[restored.question])) {
      question.value = restored.question
      drill.value = restored.drill
    }
  }
  restoreFocus = false
})
const past = computed(() => skilled.value && filter.value === 'all' && !textQuery(search.value)
  ? data.value?.skill.filter(historical) || [] : [])
watch([data, target, axis], () => {
  if (past.value.some(r => r.key === target.value)) pastOpen.value = true
})
const rows = computed(() => {
  const term = textQuery(search.value)
  const key = sort.value
  return (data.value?.[axis.value] || []).filter(r => (filter.value === 'all' || r.counts[filter.value])
    && (pastOpen.value || !past.value.length || !historical(r))
    && (!term || [displayName(r), r.name, r.subtitle, ...r.terms, ...Object.keys(r.cells)].some(v => textQuery(v).includes(term))))
    .sort((a, b) => Number(historical(a)) - Number(historical(b))
      || Number(unavailable(a, key)) - Number(unavailable(b, key))
      || (descending.value ? 1 : -1) * (b.counts[key] - a.counts[key]) || b.counts.all - a.counts.all)
})
function togglePast() {
  if (pastOpen.value && active.value && historical(active.value)) choose(axis.value)
  pastOpen.value = !pastOpen.value
  nextTick(() => list.value?.querySelector(pastOpen.value ? '[data-past=true]' : '[aria-current=true]')
    ?.scrollIntoView({ block: 'nearest' }))
}
const active = computed(() => rows.value.find(r => r.key === target.value) || rows.value[0])
const selection = computed<Selection | undefined>(previous => {
  if (!data.value || !active.value) return
  const next = { ...ctx.value, axis: axis.value, key: active.value.key, revision: data.value.revision }
  return previous && previous.session === next.session && previous.className === next.className
    && previous.limit === next.limit && previous.revision === next.revision && previous.axis === next.axis
    && previous.key === next.key ? previous : next
})
const { value: detail, error: failed, reload: retry } = useCauseRead(() => {
  const selected = selection.value
  if (selected) return signal => causeApi.detail(selected, signal)
})
const columns = computed(() => unique(rows.value.flatMap(r => Object.keys(r.cells))).sort(byQuestion))
const maxCell = computed(() => Math.max(1, ...rows.value.flatMap(r => Object.values(r.cells))))
const maxCount = computed(() => Math.max(1, ...rows.value.map(r => r.counts.all)))
const comparable = computed(() => data.value?.[axis.value].some(r => r.comparable > 0))
const sorts = computed<Cohort[]>(() => {
  const available: Cohort[] = skilled.value ? ['repeat', 'again', 'better'] : ['repeat', 'again']
  return ['all', ...available.filter(g => rows.value.some(row => row.counts[g] && !unavailable(row, g)))]
})
const filters = computed<Cohort[]>(() => skilled.value ? ['repeat', 'again', 'both', 'better', 'pending', 'absent'] : ['repeat', 'again', 'both'])
type Roster = { group: Cohort; id?: number; base?: string; subset?: number[]; title?: string }
const roster = ref<Roster>()
const blocked = computed(() => !!(roster.value || sheet.value || image.value || extra.value))
function resetFilters() { search.value = ''; filter.value = 'all' }
function resetFocus() { drill.value = ''; question.value = ''; roster.value = undefined }
function closeLayers() {
  resetFocus()
  extra.value = undefined
  image.value = ''
  sheet.value = null
}
watch([() => props.sessionId, () => props.revision], () => {
  resetFilters()
  expanded.value = false
  pastOpen.value = false
  closeLayers()
})
watch([scope, limit], () => { closeLayers(); pastOpen.value = false; filter.value = 'all' })
function refresh() {
  closeLayers()
  reload()
}
watch(() => props.location, loc => {
  const lens = loc?.causeView === 'mechanisms' ? 'kind' : 'skill'
  const key = loc?.causeView === 'steps' ? loc.step : loc?.causeView === 'mechanisms' ? loc.mechanism : ''
  if (key !== target.value || lens !== axis.value) {
    resetFocus()
    target.value = key
    axis.value = lens
    resetFilters()
    sort.value = 'all'
    descending.value = true
  }
}, { immediate: true })
function choose(lens: Lens, key = '', q = '', item = '') {
  if (lens !== axis.value && question.value && !item) {
    const matching = data.value?.[lens].find(r => (!key || r.key === key) && r.cells[question.value])
    if (matching) { q = question.value; key = matching.key }
  }
  resetFocus()
  extra.value = undefined
  if (axis.value !== lens || item) {
    resetFilters()
    sort.value = 'all'
    descending.value = true
  }
  axis.value = lens
  target.value = key
  question.value = q
  drill.value = item
  emit('navigate', lens === 'skill' ? { causeView: 'steps', step: key } : { causeView: 'mechanisms', mechanism: key })
}
function flip(key = '') {
  const lens = skilled.value ? 'kind' : 'skill'
  const linked = detail.value?.events.find(e => e.exam === ctx.value.session && e.state === 'independent'
    && e[lens] && (!key || e[lens] === key) && (!question.value || e.q === question.value)
    && (!drill.value || e.case_id === drill.value))
  choose(lens, linked?.[lens] || key, question.value, linked?.case_id)
}
function reorder(g: Cohort) {
  descending.value = g !== sort.value || !descending.value
  sort.value = g
}
function show(group: Cohort, id?: number, base?: string, subset?: number[], title?: string) {
  roster.value = { group, id, base, subset, title }
}
function people(key: string, g: Cohort) {
  choose(axis.value, key)
  show(g)
}
function original(e: Attempt | Missing, examName?: string) {
  const id = 'exam' in e ? e.exam : ctx.value.session
  if (e.image && e.image.startsWith('/api/sessions/' + id + '/score-import/')) {
    image.value = e.image
    return
  }
  paperExam.value = id
  paperName.value = examName || data.value?.exams.find(x => x.id === id)?.name || '历史考试'
  const member = 'reason' in e ? e.member : detail.value?.members.find(m => m.id === e.uid)
  sheet.value = { kind: 'roster', title: 'reason' in e ? e.reason : readable(e.name) || e.kind || '作答记录', reason: '学生作答',
    initialId: e.uid, questionId: e.q, students: [{ student_id: e.uid, student_name: member?.name || '学生',
      class_name: member?.group || scope.value, papers: [{ sessionId: id, sessionName: paperName.value, questionIds: [e.q] }] }] }
}
function openQuestion(q: string) { emit('openQuestion', q) }
function keydown(e: KeyboardEvent) {
  if (e.ctrlKey || e.altKey || e.metaKey || (e.target as HTMLElement).closest('input,textarea,select,[contenteditable]')) return
  if (e.key === 'Escape' && !blocked.value) {
    queueMicrotask(() => {
      if (e.defaultPrevented) return
      if (drill.value) drill.value = ''
      else if (question.value) question.value = ''
      else expanded.value = false
    })
    return
  }
  if (blocked.value || !active.value || !['ArrowUp', 'ArrowDown'].includes(e.key)) return
  e.preventDefault()
  const next = rows.value[rows.value.indexOf(active.value) + (e.key === 'ArrowDown' ? 1 : -1)]
  if (next) choose(axis.value, next.key)
}
watch([() => active.value?.key, expanded, data], () => nextTick(() => {
  list.value?.querySelector('[aria-current=true]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}))
onMounted(() => window.addEventListener('keydown', keydown))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', keydown)
  workspace.value = {
    session: ctx.value.session, revision: props.revision, limit: limit.value, versions,
    expanded: expanded.value, pastOpen: pastOpen.value, question: question.value, drill: drill.value, key: active.value?.key ?? '', axis: axis.value,
  }
})
</script>

<template>
  <div class="cause-overview c4 c4-main">
    <StatePanel v-if="error" kind="error" title="错因分析读取失败" :description="error" retry-label="重新加载" @retry="refresh" />
    <StatePanel v-else-if="busy" kind="loading" title="正在核对本场和历次作答" />
    <template v-else-if="data">
      <header class="c4-line c4-wrap c4-scope">
        <AppClassFilter :model-value="scope" :classes="data.classes" all-value="" aria-label="错因分析班级" @update:model-value="emit('update:className', $event ?? '')" />
        <span v-if="data.total">参考 <b>{{ data.total }}</b> 人</span><span v-if="data.known">有明确错因 <b>{{ data.known }}</b> 人</span>
        <label>对比 <select v-model.number="limit" aria-label="对比范围" :title="data.exams.slice(1).map(e => e.name).join('、')">
          <option :value="3">本册此前 3 场</option><option :value="1">仅上一场</option>
        </select></label>
        <button class="c4-btn push" :aria-pressed="expanded" @click="expanded = !expanded; question = ''"><Table2 :size="16" />{{ expanded ? '收起整卷分布' : '整卷分布' }}</button>
      </header>
      <div v-if="data.warnings.length" class="c4-warning">{{ data.warnings.join(' ') }} <button class="c4-link" @click="refresh">刷新</button></div>
      <div class="c4-split" :class="{ matrix: expanded }">
        <section class="c4-card c4-rank">
          <div class="c4-line c4-wrap c4-tools">
            <div class="c4-seg"><button :aria-pressed="skilled" @click="!skilled && flip()">关键步骤</button>
              <button :aria-pressed="!skilled" @click="skilled && flip()">错误类型</button></div>
            <button class="c4-link" aria-label="统计口径和数据说明" title="统计口径和数据说明" @click="extra = 'help'"><CircleHelp :size="16" /></button>
            <label class="c4-search push"><Search :size="15" /><input v-model="search" type="search" placeholder="搜步骤或题号" aria-label="搜步骤、错法或题号" @input="resetFocus" /></label>
            <select v-model="filter" aria-label="范围筛选" @change="resetFocus"><option value="all">全部</option>
              <option v-for="g in filters" :key="g" :value="g" :disabled="!comparable && ['again', 'both', 'better'].includes(g)">{{ cohorts[g] }}</option></select>
          </div>
          <div v-if="!rows.length" class="c4-empty">
            <p v-if="search || filter !== 'all'">没有匹配的记录</p>
            <button v-if="search || filter !== 'all'" class="c4-link" @click="resetFilters">清除筛选</button>
            <button v-else-if="skilled && data.kind.length" class="c4-link" @click="choose('kind')">查看失误机制 ›</button>
            <button v-else-if="data.missing || past.length" class="c4-link" @click="extra = 'help'">查看数据说明</button>
          </div>
          <div v-else ref="list" class="c4-scroll">
            <table v-if="expanded" class="c4-grid">
              <thead><tr><th class="app-choice-heading">{{ skilled ? '关键步骤' : '失误机制' }}</th>
                <th v-for="q in columns" :key="q">{{ q }}</th><th>合计</th></tr></thead>
              <tbody><tr class="app-choice-mark" v-for="row in rows" :key="row.key" :aria-current="row === active" :data-past="historical(row)">
                <td><button :title="displayName(row)" @click="choose(axis, row.key)">{{ displayName(row) }}</button></td>
                <td v-for="q in columns" :key="q"><button v-if="row.cells[q]" :aria-pressed="row === active && question === q"
                  :style="{ '--heat': Math.round(10 + 88 * row.cells[q]! / maxCell) + '%', color: row.cells[q]! / maxCell > .55 ? 'white' : 'var(--color-text-primary)' }"
                  :title="displayName(row) + ' · ' + q + ' · ' + row.cells[q] + ' 人'" @click="choose(axis, row.key, q)">{{ row.cells[q] }}</button></td>
                <td><button v-if="row.counts.all" @click="people(row.key, 'all')">{{ row.counts.all }}</button></td>
              </tr></tbody>
            </table>
            <div v-else class="c4-list" :style="{ '--counts': sorts.length }">
              <div class="c4-row c4-head app-choice-heading"><span>{{ skilled ? '关键步骤' : '错误类型' }}</span>
                <span>题号</span>
                <button v-for="g in sorts" :key="g" :class="{ 'c4-link': sort === g }" @click="reorder(g)">
                  {{ g === 'all' ? '失分人数' : cohorts[g] }}
                  <component :is="descending ? ArrowDown : ArrowUp" v-if="sort === g" :size="13" />
                </button>
              </div>
              <div v-for="row in rows" :key="row.key" class="c4-row app-choice-mark" :aria-current="row === active" :data-past="historical(row)">
                <button class="c4-name" :title="displayName(row)" @click="choose(axis, row.key)">{{ displayName(row) }}</button>
                <span class="c4-questions">
                  <button v-for="(_, q) in row.cells" :key="q" :aria-pressed="active === row && question === q"
                    @click="choose(axis, row.key, active === row && question === q ? '' : q)">{{ q }}</button>
                </span>
                <template v-for="g in sorts" :key="g">
                  <button v-if="row.counts[g]" :class="{ good: g === 'better', warn: g === 'again' }"
                    :aria-label="cohorts[g] + ' · ' + displayName(row) + ' ' + row.counts[g] + ' 人'" @click="people(row.key, g)">
                    <i v-if="g === 'all'" class="c4-meter"><i :style="{ width: 100 * row.counts.all / maxCount + '%' }" /></i>
                    <b>{{ row.counts[g] }}</b> 人
                  </button>
                  <span v-else></span>
                </template>
              </div>
            </div>
          </div>
          <button v-if="pastOpen && past.length" class="c4-past" aria-expanded="true" @click="togglePast">
            <ChevronDown :size="15" />收起历史失分
          </button>
          <div class="c4-line c4-bottom"><small>{{ expanded ? '点格子查看小问，点行名返回整卷。合计按学生去重。' : '↑ ↓ 换行　W / S 换学生　Esc 返回' }}</small>
            <button class="c4-link push" @click="extra = 'links'">其他关联 ›</button></div>
        </section>
        <aside class="c4-card c4-scroll">
          <CauseFocus v-if="detail && selection && active" :key="axis + active.key" :selection="selection" :row="active" :detail="detail"
            :exams="data.exams" :question="question" :drill="drill" :blocked="blocked"
            @drill="drill = $event" @filter="question = $event" @flip="flip"
            @question="openQuestion" @paper="original" @roster="show" />
          <div v-else-if="active || failed" class="c4-empty">{{ failed || '正在读取作答…' }}
            <template v-if="failed"><button @click="retry">重试</button><button @click="refresh">刷新统计</button></template></div>
        </aside>
      </div>
      <CauseHistory v-if="roster && selection && detail && active" :selection="selection" :row="active" :detail="detail"
        :initial="roster.group" :initial-id="roster.id" :base="roster.base" :subset="roster.subset" :title="roster.title"
        :reading="!!sheet || !!image" :book="data.exams[0]!.order" @close="roster = undefined" @paper="original" @question="openQuestion" @reload="refresh" />
      <CauseExtras v-if="extra" :mode="extra" :data="data" :ctx="ctx" @close="extra = undefined" @reload="refresh"
        @inspect="extra = $event" @history="resetFilters(); pastOpen = true; extra = undefined"
        @go="(key, q) => choose('kind', key, q)" @paper="original" />
      <AppDialog :open="!!image" title="导入答卷" width="wide" @update:open="image = ''"><img v-if="image" :src="image" alt="导入答卷图像" /></AppDialog>
      <CauseDetailDrawer v-if="sheet" :target="sheet" :session-id="paperExam" :session-name="paperName" :themes="[]" :class-name="scope" @close="sheet = null" />
    </template>
    <StatePanel v-else kind="empty" title="请选择考试" />
  </div>
</template>
