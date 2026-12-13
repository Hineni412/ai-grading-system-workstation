<script setup lang="ts">
import AppHelpTooltip from '../components/design-system/AppHelpTooltip.vue'
import { ChevronDown } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { assemblyApi, type AssemblyQuestion } from '../api/assembly'
import type { TrainingOverviewNode } from '../api/training'
import AppIconButton from '../components/design-system/AppIconButton.vue'
import AppButton from '../components/design-system/AppButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import StatusBadge from '../components/design-system/StatusBadge.vue'
import KnowledgeTrainingTabs from '../components/knowledge-training/KnowledgeTrainingTabs.vue'
import SemesterPrompt from '../components/knowledge-training/SemesterPrompt.vue'
import OverviewItemCards from '../components/knowledge-overview/OverviewItemCards.vue'
import OverviewScopeBar from '../components/knowledge-overview/OverviewScopeBar.vue'
import OverviewTierBar from '../components/knowledge-overview/OverviewTierBar.vue'
import StudentStandingView from '../components/knowledge-overview/StudentStandingView.vue'
import StudentTierChips from '../components/knowledge-overview/StudentTierChips.vue'
import TypeStuckChainDialog from '../components/knowledge-overview/TypeStuckChainDialog.vue'
import { STANDING_TIER_META, compareFocusNodes, examCoverageLabel, focusHeatSteps, formatPercent, isFocusStudent,
  nodeMastery, priorityFocusCounts, shortNodeName, sortStudentChips, studentChipTitle, studentWeakShares } from '../components/knowledge-overview/model'
import { chapterMetrics, rateBand, isItem, nodeLocation, relatedNodes, volumeItems } from '../components/knowledge-overview/metrics'
import { saveEvidenceScope, semesterEvidenceQuery } from '../features/evidence-scope/session'
import { openStudentStuckChain } from '../features/student-stuck-chain/dialog'
import { presetFocusedTraining } from '../features/training/paper-selection-session'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../stores/mastery-overview'
import '../styles/knowledge-overview.css'
import '../styles/knowledge-graph.css'
const route = useRoute(), router = useRouter()
const QuestionContentRenderer = defineAsyncComponent(() => import('../components/question-bank/QuestionContentRenderer.vue'))
const curriculum = useCurriculumScopeStore(), store = useMasteryOverviewStore()
const overview = computed(() => store.overview)
const typeMode = computed(() => overview.value?.target_kind === 'type')
const view = computed(() => {
  const v = route.query.view
  if (v === 'types' || v === 'weak' || v === 'chapters') return 'types'
  if (route.query.focus) return 'types'
  return 'students'
})
const viewScroll = { students: 0, types: 0 }
watch(view, async (current, previous) => {
  const workspace = document.getElementById('main-workspace')
  if (!workspace) return
  viewScroll[previous] = workspace.scrollTop
  await nextTick()
  workspace.scrollTop = viewScroll[current]
})
const overviewMetricNote = computed(() => view.value === 'students'
  ? `学情关注显示该生本册${typeMode.value ? '题型' : '训练目标'}的档位与作答覆盖，点击表头按明显薄弱项数排序。位置和最近走势按学生视图选定的考试范围计算。`
  : '优先讲评指数结合优先补弱占比、同难度掌握差距、考频和常考难度。还不稳的优先补弱项按 0.45 人计入占比。')
const targets = computed(() => volumeItems(overview.value?.nodes ?? [])
  .filter(node => node.target_kind === 'knowledge' ? node.kind === 'topic'
    : node.kind === (node.target_kind === 'type' || typeMode.value ? 'type' : 'skill')))
const studentsById = computed(() => new Map((overview.value?.students ?? []).map(s => [s.student_id, s])))
const weakShares = computed(() => studentWeakShares(targets.value))
const priorities = computed(() => targets.value.slice().sort(compareFocusNodes)
  .map(node => ({ node, counts: priorityFocusCounts(node) }))
  .filter(({ node, counts }) => node.distribution.weak > 0 || (counts?.unsteady ?? 0) > 0)
  .slice(0, 5)
  .map(({ node, counts }) => ({
    node,
    priorityCount: counts ? counts.weak + counts.unsteady : null,
    chips: sortStudentChips(node.students.filter(isFocusStudent), studentsById.value, weakShares.value),
  })))
const priorityRanks = computed(() => new Map(priorities.value.map(({ node }, index) => [node.knowledge_key, index + 1])))
const selectedKey = computed(() => typeof route.query.focus === 'string' ? route.query.focus : '')
const selected = computed(() => view.value === 'types'
  ? overview.value?.nodes.find(n => isItem(n) && n.knowledge_key === selectedKey.value) ?? null : null)
const related = computed(() => !typeMode.value && overview.value && selected.value ? relatedNodes(overview.value, selectedKey.value) : [])
const keyStepStats = computed(() => store.keyStepStats)
const keyStepStatsLoading = computed(() => store.keyStepState === 'loading')
const showsKeySteps = computed(() => view.value === 'students' || selected.value?.kind === 'type')
const keyStepPublicationPending = computed(() => showsKeySteps.value && store.keyStepPublicationPending)
const showRefreshStatus = computed(() => store.publicationPending
  || keyStepPublicationPending.value || (showsKeySteps.value && store.keyStepState === 'error'))
const definitionOpen = ref(false)
const definitionClamped = ref(false)
const keyStepsAll = ref(false)
const openKeyStep = ref('')
const typicalOpen = ref(false)
const openOtherGroups = ref<Set<string>>(new Set())

function tierDotColor(studentId: string): string {
  const tier = studentsById.value.get(studentId)?.standing?.semester?.tier
  return tier ? STANDING_TIER_META[tier].color : 'var(--color-border-strong)'
}
function jumpToStudent(studentId: string) {
  void router.push({ name: 'knowledge-overview', query: { view: 'students', student: studentId } })
}
const heatSteps = computed(() => focusHeatSteps(targets.value))
function chapterItems(items: TrainingOverviewNode[]) {
  return typeMode.value ? items.filter(n => n.kind !== 'type' || n.evidence_student_count > 0) : items
}

function refreshOverview(): void {
  if (store.publicationPending || store.loadState === 'error' || store.loadState === 'stale-error') {
    void store.load(curriculum.selectedVolumeId, true)
  }
  if (showsKeySteps.value) store.ensureKeySteps(curriculum.selectedVolumeId, true)
}

const typeKeySteps = computed(() => {
  const rows = selected.value?.kind === 'type'
    ? keyStepStats.value?.types[selected.value.knowledge_key] ?? []
    : []
  return rows.filter(step => step.observed > 0).slice().sort((a, b) => b.rate - a.rate)
})
const visibleTypeKeySteps = computed(() => keyStepsAll.value ? typeKeySteps.value : typeKeySteps.value.slice(0, 5))
const chainOpen = ref(false)
const typeChains = computed(() => selected.value?.kind === 'type'
  ? keyStepStats.value?.chains[selected.value.knowledge_key] ?? null : null)
const studentNames = computed(() => new Map(
  (overview.value?.students ?? []).map(s => [s.student_id, s.student_name])))

function openKeyStepStudent(studentId: string, key: string): void {
  openStudentStuckChain(studentId, key)
}

function sessionShortName(name: string): string {
  return name.replace(/学情反馈$/, '') || name
}

function questionParent(label: string): string {
  return label.replace(/[（(].*$/, '').replace(/^Q/i, '')
}

function measureDefinitionClamp(): void {
  if (definitionOpen.value) return
  const element = drawer.value?.querySelector<HTMLElement>('.mastery-map-definition')
  definitionClamped.value = Boolean(element && element.scrollHeight > element.clientHeight + 1)
}

function toggleDefinition(): void {
  definitionOpen.value = !definitionOpen.value
}

const otherQuestionGroups = computed(() => {
  const items = selected.value?.other_questions ?? []
  const groups = new Map<string, { session: string; parent: string; items: typeof items; min: number | null }>()
  for (const item of items) {
    const parent = questionParent(item.question_label)
    const key = `${item.session_name}|${parent}`
    const group = groups.get(key) ?? { session: item.session_name, parent, items: [], min: null as number | null }
    group.items.push(item)
    if (item.class_rate !== null && (group.min === null || item.class_rate < group.min)) group.min = item.class_rate
    groups.set(key, group)
  }
  return [...groups.entries()].map(([key, group]) => {
    const rates = group.items.map(item => item.class_rate).filter((rate): rate is number => rate !== null).sort((a, b) => a - b)
    const low = rates[0]
    const high = rates[rates.length - 1]
    return {
      key,
      session: sessionShortName(group.session),
      parent: group.parent,
      items: group.items,
      min: group.min ?? 0,
      range: low === undefined ? '暂无' : low === high ? formatPercent(low) : `${formatPercent(low)}–${formatPercent(high)}`,
    }
  }).sort((a, b) => a.min - b.min)
})

function toggleOtherGroup(key: string): void {
  const next = new Set(openOtherGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  openOtherGroups.value = next
}

watch([selected, () => curriculum.selectedVolumeId, () => store.scopeSelection, view], ([node]) => {
  definitionOpen.value = false
  definitionClamped.value = false
  void nextTick(measureDefinitionClamp)
  keyStepsAll.value = false
  chainOpen.value = false
  openKeyStep.value = ''
  typicalOpen.value = false
  openOtherGroups.value = new Set()
  if (node?.kind === 'type' || view.value === 'students') store.ensureKeySteps(curriculum.selectedVolumeId)
})
const hiddenTypeCount = computed(() => typeMode.value
  ? (overview.value?.nodes ?? []).filter(n => n.kind === 'type' && n.in_volume !== false && n.evidence_student_count === 0).length
  : 0)
const chapters = computed(() => chapterMetrics(overview.value?.nodes ?? []))
const examined = computed(() => chapters.value.filter(c => c.evidence > 0))
const unexamined = computed(() => chapters.value.filter(c => c.evidence === 0))
const legacy = computed(() => {
  const groups = new Map<string, TrainingOverviewNode[]>()
  for (const node of overview.value?.nodes ?? []) {
    if (node.in_volume !== false || !isItem(node)) continue
    const key = node.display_name.split(/[|｜]/).slice(0, 2).join('｜')
    groups.set(key, [...(groups.get(key) ?? []), node])
  }
  return [...groups].map(([label, nodes]) => ({ label, nodes }))
})
const drawer = ref<HTMLElement | null>(null)
let originalCell: HTMLElement | null = null
function queryFor(focus = selectedKey.value) {
  return view.value === 'types'
    ? { view: 'types', ...(focus ? { focus } : {}) }
    : { view: 'students' }
}
function select(node: TrainingOverviewNode, event?: MouseEvent) {
  if (event?.currentTarget instanceof HTMLElement) originalCell = event.currentTarget
  else if (!selected.value) originalCell = findCell(node.knowledge_key)
  void router.replace({ name: 'knowledge-overview', query: queryFor(node.knowledge_key) })
}
async function close() {
  if (!selectedKey.value) return
  await router.replace({ name: 'knowledge-overview', query: queryFor('') })
  await nextTick()
  if (originalCell?.isConnected) originalCell.focus({ preventScroll: true })
  originalCell = null
}
function onBlank(event: MouseEvent) {
  const target = event.target as HTMLElement
  if (!target.closest('button, [role="button"], summary, a, input, tr, .mastery-map-drawer, .overview-scope-definition')) void close()
}
function onEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented || !selectedKey.value
    || document.querySelector('.app-dialog, .overview-refresh-popover[data-state="open"]')) return
  event.preventDefault()
  void close()
}
function findCell(key: string): HTMLElement | null {
  return [...document.querySelectorAll<HTMLElement>('[data-knowledge]')].find(n => n.dataset.knowledge === key) ?? null
}
function train(node: TrainingOverviewNode) {
  const student_ids = node.students.filter(s => s.tier === 'weak').map(s => s.student_id)
  if (!student_ids.length || (node.kind !== 'skill' && node.kind !== 'type' && node.target_kind !== 'knowledge')) return
  saveEvidenceScope(semesterEvidenceQuery({ mode: 'selected', student_ids }, curriculum.selectedVolumeId))
  presetFocusedTraining({ targetKeys: [node.knowledge_key], rangeKeys: node.section_key ? [node.section_key] : [] })
  void router.push({ name: 'training', query: { mode: 'setup' } })
}
function questions(node: TrainingOverviewNode) {
  void router.push({ name: 'student-evidence', params: { studentId: 'group' }, query: { mode: 'questions', knowledge: node.knowledge_key, klabel: node.display_name, from: 'overview' } })
}
const typicalQuestion = ref<AssemblyQuestion | null>(null)
const typicalState = ref<'loading' | 'ready' | 'error'>('loading')
const typicalRetry = ref(0)
let typicalRequest = 0
watch([() => selected.value?.typical_question?.bank_question_id, typicalRetry], async ([id]) => {
  const ticket = ++typicalRequest
  typicalQuestion.value = null
  if (!id) return
  typicalState.value = 'loading'
  try {
    const result = await assemblyApi.resolveQuestions([id])
    if (ticket !== typicalRequest) return
    typicalQuestion.value = result.items.find(q => q.id === id) ?? null
    typicalState.value = 'ready'
  } catch {
    if (ticket === typicalRequest) typicalState.value = 'error'
  }
}, { immediate: true })
watch(() => selected.value?.knowledge_key, async key => {
  await nextTick()
  if (!key || selected.value?.knowledge_key !== key) return
  if (!originalCell?.isConnected) {
    originalCell = findCell(key)
    const fold = originalCell?.closest('details')
    if (fold) fold.open = true
    originalCell?.scrollIntoView({ block: 'nearest' })
  }
  if (drawer.value) drawer.value.scrollTop = 0
  drawer.value?.focus({ preventScroll: true })
  void nextTick(measureDefinitionClamp)
}, { immediate: true })
onMounted(() => {
  void router.replace({
    name: 'knowledge-overview',
    query: view.value === 'types' ? queryFor()
      : { view: 'students', ...(typeof route.query.student === 'string' ? { student: route.query.student } : {}) },
  })
  if (view.value === 'students') store.ensureKeySteps(curriculum.selectedVolumeId)
  document.addEventListener('keydown', onEscape)
})
onBeforeUnmount(() => {
  store.stopReading()
  document.removeEventListener('keydown', onEscape)
})
</script>
<template>
  <section class="knowledge-graph-view knowledge-overview-view knowledge-training-page"
    :class="{ 'has-standing-workspace': view === 'students' && overview }" aria-labelledby="knowledge-graph-title" @click="onBlank">
    <PageHeader title="知识与训练" title-id="knowledge-graph-title" class="knowledge-training-header">
      <template #navigation><KnowledgeTrainingTabs /></template>
    </PageHeader>
    <OverviewScopeBar v-if="curriculum.selectedVolumeId" :weak-share-note="overviewMetricNote">
      <AppHelpTooltip v-if="overview?.warnings.length" class="overview-data-notes" :label="`数据说明（${overview.warnings.length}）`"><ul><li v-for="warning in overview.warnings" :key="warning">{{ warning }}</li></ul></AppHelpTooltip>
      <template #scope-status>
        <div v-if="overview && showRefreshStatus && store.loadState !== 'stale-error'" class="overview-refresh-status">
          <PopoverRoot>
            <PopoverTrigger type="button" class="overview-refresh-trigger" aria-label="查看学情更新说明">
              <StatusBadge tone="info" :label="store.publicationPending || keyStepPublicationPending ? '待更新' : '统计暂不可用'" aria-hidden="true" />
              <ChevronDown :size="13" aria-hidden="true" />
            </PopoverTrigger>
            <PopoverPortal>
              <PopoverContent class="overview-refresh-popover app-notice-detail fx-popover" data-tone="info"
                align="start" :side-offset="6" :collision-padding="12" aria-label="学情刷新说明">
                <p>{{ store.publicationPending || keyStepPublicationPending ? '发布后会更新，也可以手动更新学情。' : '关键步骤统计暂时无法读取，可以重试。' }}</p>
                <AppButton variant="secondary" size="small" :disabled="store.loadState === 'loading' || keyStepStatsLoading" @click="refreshOverview">更新学情</AppButton>
              </PopoverContent>
            </PopoverPortal>
          </PopoverRoot>
          <span v-if="store.publicationPending || keyStepPublicationPending" role="status">{{ store.publicationPending ? '当前显示上次结果' : keyStepStats ? '关键步骤显示上次结果' : '等待关键步骤统计发布' }}</span>
        </div>
      </template>
      <div v-if="overview" class="overview-view-switch">
        <div class="app-segmented" role="group" aria-label="学情视图">
          <button type="button" :aria-pressed="view === 'students'" :class="{ 'is-active': view === 'students' }" @click="router.replace({ name: 'knowledge-overview', query: { view: 'students' } })">看学生</button>
          <button type="button" :aria-pressed="view === 'types'" :class="{ 'is-active': view === 'types' }" @click="router.replace({ name: 'knowledge-overview', query: { view: 'types' } })">看题型</button>
        </div>
      </div>
    </OverviewScopeBar>

    <SemesterPrompt v-if="!curriculum.selectedVolumeId" />
    <StatePanel v-else-if="store.loadState === 'loading' && !overview" kind="loading" title="正在汇总本学期掌握度…" />
    <StatePanel
      v-else-if="store.loadState === 'error'"
      kind="error"
      :title="store.errorMessage || '学情暂时无法读取'"
      retry-label="重新加载"
      @retry="refreshOverview"
    />
    <template v-if="overview && curriculum.selectedVolumeId">
      <FeedbackBanner
        v-if="store.loadState === 'stale-error'"
        tone="warning"
        title="当前显示上次成功读取的结果，最新内容暂时无法确认。"
        action-label="重新加载"
        @action="refreshOverview"
      />
      <KeepAlive>
        <StudentStandingView v-if="view === 'students'" :overview="overview" :stuck-counts="keyStepStats?.student_stuck_counts ?? null" />
      </KeepAlive>

      <template v-if="view === 'types'">
        <p v-if="examined.length || priorities.length" class="overview-types-legend">
          <span class="mastery-tier-legend overview-distribution-key"><span class="is-weak">明显薄弱</span><span class="is-unsteady">还不稳</span><span class="is-stable">较稳定</span><span class="is-insufficient">证据不足</span></span>
          <span>数字是明显薄弱人数</span>
          <span>优先讲评指数 <i v-for="i in 5" :key="i" class="heat-swatch" :class="`heat-${i - 1}`" aria-hidden="true" /> 底色越深，越优先讲评</span>
          <span v-if="typeMode && hiddenTypeCount">尚未考查的 {{ hiddenTypeCount }} 个题型已隐藏</span>
        </p>
        <section v-if="priorities.length" class="overview-card overview-top5" aria-label="先讲这几个">
          <header class="overview-card__header"><h2>先讲这几个</h2><span>当前范围优先讲评指数前 5 项</span></header>
          <div class="top5-grid">
            <article v-for="({ node, priorityCount, chips }, index) in priorities" :key="node.knowledge_key" class="overview-top-card"
              :class="{ 'is-selected': selectedKey === node.knowledge_key }" :data-knowledge="node.knowledge_key"
              role="button" tabindex="0" :aria-pressed="selectedKey === node.knowledge_key"
              @click="select(node, $event)" @keydown.enter.self.prevent="select(node)" @keydown.space.self.prevent="select(node)">
              <div class="overview-top-title"><span class="overview-item-rank">{{ '①②③④⑤'[index] }}</span><strong>{{ shortNodeName(node) }}</strong></div>
              <small class="overview-location">{{ nodeLocation(node, overview.nodes) }}</small>
              <small class="overview-top-mast">{{ examCoverageLabel(node) }}</small>
              <div class="overview-top-weak">
                <span>优先补弱 <b class="overview-top-priority-count">{{ priorityCount ?? '—' }}</b>{{ priorityCount != null ? ' 人' : '' }}</span>
                <span>明显薄弱 <b>{{ node.distribution.weak }}</b> 人</span>
              </div>
              <OverviewTierBar :distribution="node.distribution" />
              <small class="overview-top-mast">掌握度 {{ formatPercent(nodeMastery(node)) }}</small>
              <div class="overview-top-chips">
                <button v-for="entry in chips.slice(0, 8)" :key="entry.student_id" type="button"
                  class="standing-chip" :title="studentChipTitle(entry, studentsById.get(entry.student_id))" @click.stop="jumpToStudent(entry.student_id)">
                  <i :style="{ background: tierDotColor(entry.student_id) }" />{{ studentsById.get(entry.student_id)?.student_name ?? entry.student_id }}
                </button>
                <span v-if="chips.length > 8" class="more-n">+{{ chips.length - 8 }}</span>
              </div>
              <button v-if="node.distribution.weak > 0" type="button" class="drawer-inline-toggle app-text-action" @click.stop="train(node)">给明显薄弱的 {{ node.distribution.weak }} 人出训练</button>
            </article>
          </div>
        </section>
        <StatePanel v-else compact kind="empty"
          :title="examined.length ? '当前范围暂无明显薄弱或优先补弱的目标' : '本册还没有可用于讲评的作答记录'"
          :description="!examined.length && typeMode && hiddenTypeCount ? `尚未考查的 ${hiddenTypeCount} 个题型已隐藏。` : undefined" />
        <h2 v-if="examined.length" class="overview-sec-title">按章节看全部<span>点击卡片查看详情</span></h2>
        <section v-for="row in examined" :key="row.chapter.knowledge_key" class="overview-card overview-chapter-block">
          <header class="chapter-head"><strong>{{ shortNodeName(row.chapter) }}</strong><span class="csub">已考 {{ row.evidence }} 项</span></header>
          <OverviewItemCards :nodes="chapterItems(row.items)" :catalog="overview.nodes" :heat="heatSteps"
            :priority-ranks="priorityRanks" :selected-key="selectedKey" :show-kind="!typeMode" @select="select" />
        </section>
        <details v-if="unexamined.length" class="mastery-map-fold"><summary>尚未考查的 {{ unexamined.length }} 章</summary>
          <section v-for="row in unexamined" :key="row.chapter.knowledge_key" class="overview-card overview-chapter-block">
            <header class="chapter-head"><strong>{{ shortNodeName(row.chapter) }}</strong><span class="csub">已考 0 项</span></header>
            <OverviewItemCards :nodes="chapterItems(row.items)" :catalog="overview.nodes" :heat="heatSteps"
              :priority-ranks="priorityRanks" :selected-key="selectedKey" :show-kind="!typeMode" @select="select" />
          </section>
        </details>
        <details v-if="legacy.length" class="mastery-map-fold mastery-map-legacy"><summary>往届内容（本学期考试涉及 · {{ legacy.reduce((sum, g) => sum + g.nodes.length, 0) }} 项）</summary>
          <p>往届内容不计入本册数字。</p>
          <section v-for="group in legacy" :key="group.label" class="overview-card overview-chapter-block">
            <header class="chapter-head"><strong>{{ group.label }}</strong></header>
            <OverviewItemCards :nodes="group.nodes" :catalog="overview.nodes" :heat="heatSteps"
              :priority-ranks="priorityRanks" :selected-key="selectedKey" show-kind @select="select" />
          </section>
        </details>
      </template>

      <Transition name="fx-drawer-right">
      <aside v-if="selected" ref="drawer" class="mastery-map-drawer overview-drawer" tabindex="-1" role="region" :aria-label="`${shortNodeName(selected)}详情`">
        <header class="mastery-map-drawer__top"><div><span class="mastery-map-type">{{ selected.kind === 'skill' ? '关键步骤' : selected.kind === 'type' ? '题型' : '知识点' }}</span><h2>{{ shortNodeName(selected) }}</h2><p class="overview-location">属于 {{ nodeLocation(selected, overview.nodes) }}</p></div><AppIconButton label="关闭详情" @click="close" icon="close" /></header>
        <template v-if="selected.definition">
          <p class="mastery-map-definition fx-disclosure-clamp" :class="{ 'is-clamped': !definitionOpen }" @transitionend="measureDefinitionClamp">{{ selected.definition }}</p>
          <button :aria-expanded="definitionOpen" v-if="definitionOpen || definitionClamped" type="button" class="drawer-inline-toggle app-disclosure app-disclosure--caret" @click="toggleDefinition">{{ definitionOpen ? '收起' : '展开' }}</button>
        </template>
        <div class="mastery-map-overview">
          <div class="mastery-map-mastery"><span>群体掌握度</span><strong>{{ formatPercent(nodeMastery(selected)) }}</strong><small>80% 群体区间 {{ formatPercent(selected.group_interval_low) }}–{{ formatPercent(selected.group_interval_high) }}</small></div>
          <p class="overview-location">有证据 {{ selected.evidence_student_count }} 人</p>
        </div>
        <div class="mastery-map-tier-strip"><OverviewTierBar :distribution="selected.distribution" show-counts /></div>
        <div class="mastery-map-drawer-actions mastery-map-drawer-actions--top"><AppButton v-if="(selected.kind === 'skill' || selected.kind === 'type' || selected.target_kind === 'knowledge') && selected.distribution.weak > 0" variant="primary" @click="train(selected)">给明显薄弱的 {{ selected.distribution.weak }} 人出训练卷</AppButton><AppButton @click="questions(selected)">看错题</AppButton></div>
        <section v-if="selected.kind === 'type' && typeKeySteps.length" class="drawer-key-steps" data-testid="drawer-key-steps">
          <h3>卡在哪一步<button v-if="typeChains" type="button" class="drawer-inline-toggle app-text-action" data-testid="type-chain-open" @click="chainOpen = true">看链路图</button></h3>
          <TransitionGroup name="fx-disclosure">
            <div v-for="step in visibleTypeKeySteps" :key="step.key" class="drawer-key-step">
              <button type="button" class="drawer-key-step__head app-disclosure app-disclosure--row" :aria-expanded="openKeyStep === step.key" :title="`独立失分 ${step.independent} 人 · 有记录 ${step.observed} 人，点击展开反复卡住的学生与出现位置`" @click="openKeyStep = openKeyStep === step.key ? '' : step.key">
                <span class="drawer-key-step__name app-disclosure-label">{{ step.name }}</span>
                <span class="drawer-key-step__bar" aria-hidden="true"><i :style="{ width: formatPercent(step.rate) }"></i></span>
                <span class="drawer-key-step__count">{{ step.independent }}/{{ step.observed }} 人</span>
                <span v-if="step.common" class="drawer-key-step__common" title="同一关键步骤在 ≥2 个题型中独立失分率 ≥30%：该步骤是跨题型的共性卡点，不只在这一类题上卡住学生">共性</span>
              </button>
              <Transition name="fx-disclosure">
                <div v-if="openKeyStep === step.key" class="drawer-key-step__detail">
                  <template v-if="step.repeated_students.length">
                    <p class="drawer-key-step__label">其中反复卡住</p>
                    <div class="student-tier-chips drawer-key-step__chips">
                      <button v-for="student in step.repeated_students" :key="student.student_id" type="button" class="student-tier-chip" :title="`打开 ${student.student_name} 的卡点链路并定位到此关键步骤`" @click="openKeyStepStudent(student.student_id, step.key)">{{ student.student_name }}</button>
                    </div>
                  </template>
                  <p v-else class="drawer-key-step__label drawer-key-step__label--muted">本关键步骤暂无反复卡住的学生（需同一学生 ≥2 道小问独立失分）。</p>
                  <template v-if="step.questions.length">
                    <p class="drawer-key-step__label">出现在</p>
                    <ul class="drawer-key-step__questions"><li v-for="question in step.questions" :key="`${question.session_id}|${question.parent_label}`">{{ sessionShortName(question.session_name) }} 第{{ questionParent(question.parent_label) }}题 · {{ question.sub_count }} 个小问</li></ul>
                  </template>
                </div>
              </Transition>
            </div>
          </TransitionGroup>
          <button :aria-expanded="keyStepsAll" v-if="typeKeySteps.length > 5" type="button" class="drawer-inline-toggle app-disclosure app-disclosure--caret" @click="keyStepsAll = !keyStepsAll">{{ keyStepsAll ? '收起' : `展开全部（${typeKeySteps.length}）` }}</button>
        </section>
        <StatePanel v-else-if="selected.kind === 'type' && keyStepStatsLoading" kind="loading" compact title="正在汇总关键步骤…" />
        <StatePanel v-else-if="selected.kind === 'type' && store.keyStepState === 'error'" kind="error" compact title="关键步骤暂时无法读取" retry-label="重新读取" @retry="refreshOverview" />
        <p v-if="selected.kind === 'type'" class="drawer-section-label">优先补弱和明显薄弱学生（姓名旁为考试得分率）</p>
        <StudentTierChips :node="selected" :students="overview.students" :weak-shares="weakShares" :focus-only="selected.kind === 'type'" />
        <section v-if="selected.kind === 'type' && selected.typical_question" class="mastery-map-typical">
          <p class="mastery-map-typical-lead">典型题：本班考过的这类题中得分率最低的一道 · {{ sessionShortName(selected.typical_question.session_name) }} 第{{ questionParent(selected.typical_question.question_label) }}题 · 本班得分率 {{ formatPercent(selected.typical_question.class_rate) }}</p>
          <StatePanel v-if="!selected.typical_question.bank_question_id" kind="empty" compact title="典型题未关联题库原题" />
          <StatePanel v-else-if="typicalState === 'loading'" kind="loading" compact title="正在读取典型题…" />
          <StatePanel v-else-if="typicalState === 'error'" kind="error" compact title="典型题读取失败" retry-label="重新读取" @retry="typicalRetry++" />
          <StatePanel v-else-if="!typicalQuestion" kind="empty" compact title="没有找到关联题面" />
          <template v-else>
            <div class="mastery-map-typical-stem fx-disclosure-clamp" :class="{ 'is-clamped': !typicalOpen }"><QuestionContentRenderer :blocks="typicalQuestion.rich_content?.question_blocks" :fallback="typicalQuestion.question_text" typeset-text /></div>
            <button :aria-expanded="typicalOpen" type="button" class="drawer-inline-toggle app-disclosure app-disclosure--caret" data-testid="typical-toggle" @click="typicalOpen = !typicalOpen">{{ typicalOpen ? '收起' : '展开全文' }}</button>
          </template>
          <template v-if="otherQuestionGroups.length"><p class="mastery-map-typical-lead">本班还考过这类题：</p>
            <div v-for="group in otherQuestionGroups" :key="group.key" class="drawer-other-group">
              <button type="button" class="drawer-other-group__head" :aria-expanded="openOtherGroups.has(group.key)" @click="toggleOtherGroup(group.key)">
                {{ group.session }} 第{{ group.parent }}题 · {{ group.items.length }} 个小问 · 得分率 {{ group.range }}
              </button>
              <Transition name="fx-disclosure">
                <ul v-if="openOtherGroups.has(group.key)" class="drawer-other-group__items"><li v-for="item in group.items" :key="`${item.session_name}|${item.question_label}`">{{ item.session_name }} 第{{ item.question_label }}题 · 得分率 {{ formatPercent(item.class_rate) }}</li></ul>
              </Transition>
            </div>
          </template>
        </section>
        <section v-if="!typeMode && related.length" class="mastery-map-related"><h3>{{ selected.kind === 'skill' ? '相关知识点' : '相关关键步骤' }}</h3>
          <button v-for="item in related" :key="item.node.knowledge_key" type="button" @click="select(item.node)">
            <i :class="`rate-${rateBand(nodeMastery(item.node))}`" /><span><strong>{{ shortNodeName(item.node) }}</strong><small>掌握度 {{ formatPercent(nodeMastery(item.node)) }} · 明显薄弱 {{ item.node.distribution.weak }} 人 · {{ item.association.basis === 'same_part' ? `同一小问 ${item.association.same_part_question_count} 题` : `仅同题出现 ${item.association.question_count} 题（虚线）` }}</small></span>
          </button>
          <p>关联来自题库里同时考查两者的题目，不代表两者掌握度相同。</p>
        </section>
      </aside>
      </Transition>
      <TypeStuckChainDialog v-if="selected && typeChains" v-model:open="chainOpen" :type-name="shortNodeName(selected)"
        :chains="typeChains" :student-names="studentNames" @student="openKeyStepStudent" />
    </template>
  </section>
</template>
