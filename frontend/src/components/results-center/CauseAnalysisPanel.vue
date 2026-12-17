<script setup lang="ts">
import { causeRead } from './entry-reads'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ArrowDown, ArrowUp, BookmarkCheck, ChevronDown, ChevronRight, Info, NotebookPen, Search, Table2 } from '@lucide/vue'
import { causeApi, cohorts, type Attempt, type CauseRow, type Cohort, type Context, type Lens, type Missing, type Selection } from '../../api/cause-analysis'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'
import CauseFocus from './CauseFocus.vue'
import CauseHistory from './CauseHistory.vue'
import CauseAgenda from './CauseAgenda.vue'
import CauseExtras from './CauseExtras.vue'
import { unique, volume, textQuery, byQuestion, questions, useCauseRead, scopeLabel, historical, unavailable,
  displayName, type Case, type Choice, type CauseWorkspace } from './cause-workspace'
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
const plan = ref(false)
const preview = ref(false)
const extra = ref<'help' | 'links' | 'missing' | 'methods'>()
const sheet = shallowRef<CauseDetailTarget | null>(null)
const image = ref('')
const paperExam = ref(0)
const paperName = ref('')
const list = ref<HTMLElement>()
const saved = ref<Record<string, Choice[]>>(restored?.picks ?? {})
const versions = restored?.versions ?? new Map<string, string>()
const picks = computed({ get: () => saved.value[scope.value] || [], set: v => { saved.value[scope.value] = v } })
const picked = computed(() => picks.value.map(p => p.item.id))
const covered = computed(() => unique(picks.value.flatMap(p => p.item.events.filter(e => p.selected.includes(e.q)).map(e => e.uid))))
const ctx = computed<Context>(() => ({ session: props.sessionId || 0, className: scope.value, limit: limit.value }))
const { value: data, busy, error, reload } = useCauseRead(() => {
  const context = ctx.value
  void props.revision
  if (context.session) return signal => causeRead.read(signal, context)
})
watch(data, snapshot => {
  if (!snapshot) return
  const previous = versions.get(scope.value)
  if (previous && previous !== snapshot.current_revision) picks.value = []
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
function caption(row: CauseRow) {
  if (row.subtitle) return row.subtitle
  if (row.counts.all) return '仅确认本步失分'
  if (row.counts.better) return '本场有改善'
  if (row.counts.pending) return '有待核对的作答'
  return '历史失分 · 本场未观测'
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
const sorts = computed<Cohort[]>(() => skilled.value ? ['all', 'repeat', 'again', 'better'] : ['all', 'repeat', 'again'])
const filters = computed<Cohort[]>(() => skilled.value ? ['repeat', 'again', 'both', 'better', 'pending', 'absent'] : ['repeat', 'again', 'both'])
type Roster = { group: Cohort; id?: number; base?: string; subset?: number[]; title?: string }
const roster = ref<Roster>()
const blocked = computed(() => !!(roster.value || sheet.value || image.value || preview.value || extra.value || plan.value))
function resetFilters() { search.value = ''; filter.value = 'all' }
function resetFocus() { drill.value = ''; question.value = ''; roster.value = undefined }
function closeLayers() {
  resetFocus()
  plan.value = false
  preview.value = false
  extra.value = undefined
  image.value = ''
  sheet.value = null
}
watch([() => props.sessionId, () => props.revision], () => {
  saved.value = {}
  resetFilters()
  expanded.value = false
  pastOpen.value = false
  closeLayers()
})
watch([scope, limit], () => { closeLayers(); pastOpen.value = false; filter.value = 'all' })
function refresh() {
  closeLayers()
  saved.value = {}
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
function pick(item: Case) {
  picks.value = picked.value.includes(item.id) ? picks.value.filter(p => p.item.id !== item.id)
    : [...picks.value, { item, selected: question.value ? [question.value] : questions(item.events) }]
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
  sheet.value = { kind: 'roster', title: 'reason' in e ? e.reason : e.name || e.kind || '作答记录', reason: '学生作答',
    initialId: e.uid, questionId: e.q, students: [{ student_id: e.uid, student_name: member?.name || '学生',
      class_name: member?.group || scope.value, papers: [{ sessionId: id, sessionName: paperName.value, questionIds: [e.q] }] }] }
}
function openQuestion(q: string) { emit('openQuestion', q) }
function keydown(e: KeyboardEvent) {
  if (e.ctrlKey || e.altKey || e.metaKey || (e.target as HTMLElement).closest('input,textarea,select,[contenteditable]')) return
  if (plan.value && !preview.value && e.key === 'Escape') { plan.value = false; return }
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
    session: ctx.value.session, revision: props.revision, limit: limit.value, picks: saved.value, versions,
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
        <span>参考 <b>{{ data.total }}</b> 人</span><span>有明确错因 <b>{{ data.known }}</b> 人</span>
        <label>对比 <select v-model.number="limit" aria-label="对比范围" :title="data.exams.slice(1).map(e => e.name).join('、')">
          <option :value="3">本册此前 3 场</option><option :value="1">仅上一场</option>
        </select></label>
        <button class="push c4-soft" @click="extra = 'missing'">未归因 {{ data.missing }} 条 ›</button>
        <button class="c4-link" @click="extra = 'help'"><Info :size="15" /> 统计口径</button>
        <button class="c4-btn" :aria-pressed="expanded" @click="expanded = !expanded; question = ''"><Table2 :size="16" />{{ expanded ? '收起整卷分布' : '整卷分布' }}</button>
        <button class="c4-btn" :aria-pressed="plan" @click="plan = !plan"><NotebookPen :size="16" />讲评清单 {{ picks.length || '' }}</button>
      </header>
      <div v-if="data.warnings.length" class="c4-warning">{{ data.warnings.join(' ') }} <button class="c4-link" @click="refresh">刷新</button></div>
      <div class="c4-split" :class="{ matrix: expanded }">
        <section class="c4-card c4-rank">
          <div class="c4-line c4-wrap c4-tools">
            <div class="c4-seg"><button :aria-pressed="skilled" @click="choose('skill')">按关键步骤</button>
              <button :aria-pressed="!skilled" @click="choose('kind')">按失误机制</button></div>
            <label class="c4-search push"><Search :size="15" /><input v-model="search" type="search" placeholder="搜步骤、错法或题号" aria-label="搜步骤、错法或题号" @input="resetFocus" /></label>
            <select v-model="filter" aria-label="范围筛选" @change="resetFocus"><option value="all">全部</option>
              <option v-for="g in filters" :key="g" :value="g" :disabled="!comparable && ['again', 'both', 'better'].includes(g)">{{ cohorts[g] }}</option></select>
          </div>
          <div class="c4-line c4-context">
            <button class="c4-soft" title="查看各场证据" @click="extra = 'help'">{{ scopeLabel(data, axis) }} ›</button>
            <button v-if="data.methods" class="push warn" @click="extra = 'methods'">解法待核 {{ data.methods }} 条 ›</button>
          </div>
          <div v-if="!rows.length" class="c4-empty">
            <p>{{ search || filter !== 'all' ? '没有匹配的记录' : skilled && data.coverage[0]?.import_only === data.coverage[0]?.items && data.total
              ? '本场仅导入成绩，暂无过程诊断' : skilled ? '暂无可确认的关键步骤失分或改善记录' : '本场暂无明确的失误机制' }}</p>
            <button v-if="search || filter !== 'all'" class="c4-link" @click="resetFilters">清除筛选</button>
            <button v-else-if="skilled && data.kind.length" class="c4-link" @click="choose('kind')">查看失误机制 ›</button>
            <button v-else class="c4-link" @click="extra = 'missing'">查看未归因记录 ›</button>
          </div>
          <div v-else ref="list" class="c4-scroll">
            <table v-if="expanded" class="c4-grid">
              <thead><tr><th>{{ skilled ? '关键步骤' : '失误机制' }}</th>
                <th v-for="q in columns" :key="q">{{ q }}</th><th>合计</th></tr></thead>
              <tbody><tr v-for="row in rows" :key="row.key" :aria-current="row === active" :data-past="historical(row)">
                <td><button :title="row.name" @click="choose(axis, row.key)">{{ displayName(row) }}</button></td>
                <td v-for="q in columns" :key="q"><button v-if="row.cells[q]" :aria-pressed="row === active && question === q"
                  :style="{ '--heat': Math.round(10 + 88 * row.cells[q]! / maxCell) + '%', color: row.cells[q]! / maxCell > .55 ? 'white' : 'var(--color-text-primary)' }"
                  :title="row.name + ' · ' + q + ' · ' + row.cells[q] + ' 人'" @click="choose(axis, row.key, q)">{{ row.cells[q] }}</button></td>
                <td><button :disabled="!row.counts.all" @click="people(row.key, 'all')">{{ row.counts.observed ? row.counts.all : '—' }}</button></td>
              </tr></tbody>
            </table>
            <div v-else :class="{ mechanisms: !skilled }">
              <div class="c4-row c4-head"><span></span><span>{{ skilled ? '关键步骤' : '失误机制' }} · {{ rows.length }} 项</span>
                <button v-for="g in sorts" :key="g" :class="{ 'c4-link': sort === g }" @click="reorder(g)">
                  {{ g === 'all' ? skilled ? '独立失分 / 观测' : '本场涉及' : cohorts[g] }}
                  <component :is="descending ? ArrowDown : ArrowUp" v-if="sort === g" :size="13" />
                </button><span></span>
              </div>
              <div v-for="(row, index) in rows" :key="row.key" class="c4-row" :aria-current="row === active" :data-past="historical(row)">
                <small>{{ String(index + 1).padStart(2, '0') }}</small>
                <button class="c4-name" :title="row.name + ' ' + row.subtitle" @click="choose(axis, row.key)">
                  <span><b>{{ displayName(row) }}</b><small v-if="row.volume">{{ volume(row.volume) }}</small>
                    <BookmarkCheck v-if="picks.some(p => p.item[axis] === row.key)" :size="15" /></span>
                  <small :class="{ good: !row.counts.all && row.counts.better }">{{ caption(row) }}</small>
                </button>
                <button v-for="g in sorts" :key="g" :class="{ good: g === 'better' && row.counts[g], warn: g === 'again' && row.counts[g], zero: !row.counts[g] }"
                  :title="unavailable(row, g) ? (row.counts.observed ? '暂无可比记录' : '本场无有效观测') : cohorts[g]"
                  :disabled="!row.counts[g]" :aria-label="cohorts[g] + ' · ' + row.name + (unavailable(row, g) ? ' 无可比记录' : ' ' + row.counts[g] + ' 人')" @click="people(row.key, g)">
                  <template v-if="g === 'all'">
                    <i class="c4-meter"><i :style="{ width: 100 * row.counts.all / (skilled ? row.counts.observed || 1 : maxCount) + '%' }" /></i>
                    <b>{{ skilled && !row.counts.observed ? '—' : row.counts.all }}</b><small v-if="skilled && row.counts.observed">/ {{ row.counts.observed }}</small>
                  </template>
                  <b v-else>{{ unavailable(row, g) ? '—' : row.counts[g] }}</b>
                </button>
                <button :aria-label="'查看' + row.name" @click="choose(axis, row.key)"><ChevronRight :size="15" /></button>
              </div>
            </div>
          </div>
          <button v-if="past.length" class="c4-past" :aria-expanded="pastOpen" @click="togglePast">
            <ChevronDown :size="15" />{{ pastOpen ? '收起' : '展开' }}历史失分 · 本场未观测 {{ past.length }} 项
          </button>
          <div class="c4-line c4-bottom"><small>{{ expanded ? '点格子查看小问，点行名返回整卷。合计按学生去重。' : '↑ ↓ 换行　W / S 换学生　— 表示无观测或不可比' }}</small>
            <button class="c4-link push" @click="extra = 'links'">其他关联 ›</button></div>
        </section>
        <aside class="c4-card c4-scroll">
          <CauseFocus v-if="detail && selection && active" :key="axis + active.key" :selection="selection" :row="active" :detail="detail"
            :exams="data.exams" :question="question" :drill="drill" :picked="picked" :covered="covered" :blocked="blocked"
            @drill="drill = $event" @filter="question = $event" @pick="pick" @flip="choose(skilled ? 'kind' : 'skill', $event)"
            @question="openQuestion" @paper="original" @roster="show" />
          <div v-else class="c4-empty">{{ failed || (active ? '正在读取作答…' : '请在左侧选择一项查看作答') }}
            <template v-if="failed"><button @click="retry">重试</button><button @click="refresh">刷新统计</button></template></div>
        </aside>
      </div>
      <CauseAgenda v-model:picks="picks" v-model:opened="plan" v-model:preview="preview" :total="data.total" :group="scope"
        @locate="choose($event.skill ? 'skill' : 'kind', $event.skill || $event.kind, '', $event.id)" />
      <CauseHistory v-if="roster && selection && detail && active" :selection="selection" :row="active" :detail="detail"
        :initial="roster.group" :initial-id="roster.id" :base="roster.base" :subset="roster.subset" :title="roster.title"
        :reading="!!sheet || !!image" :book="data.exams[0]!.order" @close="roster = undefined" @paper="original" @question="openQuestion" @reload="refresh" />
      <CauseExtras v-if="extra" :mode="extra" :data="data" :ctx="ctx" @close="extra = undefined" @reload="refresh"
        @go="(key, q) => choose('kind', key, q)" @paper="original" />
      <AppDialog :open="!!image" title="导入答卷" width="wide" @update:open="image = ''"><img v-if="image" :src="image" alt="导入答卷图像" /></AppDialog>
      <CauseDetailDrawer v-if="sheet" :target="sheet" :session-id="paperExam" :session-name="paperName" :themes="[]" :class-name="scope" @close="sheet = null" />
    </template>
    <StatePanel v-else kind="empty" title="请选择考试" />
  </div>
</template>
