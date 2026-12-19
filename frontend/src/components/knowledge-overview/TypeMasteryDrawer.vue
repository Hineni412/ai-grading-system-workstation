<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { assemblyApi, type AssemblyQuestion } from '../../api/assembly'
import type { TrainingOverviewNode } from '../../api/training'
import { saveEvidenceScope, semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { presetFocusedTraining } from '../../features/training/paper-selection-session'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import OverviewTierBar from './OverviewTierBar.vue'
import StudentTierChips from './StudentTierChips.vue'
import TypeStuckChainDialog from './TypeStuckChainDialog.vue'
import { typeBranches } from './step-trace'
import { formatPercent, nodeMastery, shortNodeName, studentWeakShares } from './model'
import { nodeLocation, rateBand, relatedNodes, volumeItems } from './metrics'
import { useTypeMasterySource, type MasteryOrigin } from './type-mastery-source'
import '../../styles/knowledge-overview.css'
import '../../styles/knowledge-graph.css'

const props = withDefaults(defineProps<{
  targetKey: string
  volumeId: string | null
  origin: MasteryOrigin
  scopeClassIds?: string[] | null
  showTypical?: boolean
}>(), { showTypical: undefined })
const open = defineModel<boolean>('open', { required: true })
const route = useRoute(), router = useRouter()
const QuestionContentRenderer = defineAsyncComponent(() => import('../question-bank/QuestionContentRenderer.vue'))
const QuestionAnswerPreview = defineAsyncComponent(() => import('../question-bank/QuestionAnswerPreview.vue'))
const { classes, scope, overview, loadState, keyStepStats, keyStepState, publicationPending, refresh } =
  useTypeMasterySource(props, () => open.value)
const showExample = computed(() => props.showTypical ?? (props.origin === 'overview'))
const drawer = ref<HTMLElement | null>(null)
const relatedKey = ref('')
const selectedKey = computed(() => relatedKey.value || props.targetKey)
const selected = computed(() => open.value && props.volumeId && props.scopeClassIds?.length !== 0
  ? overview.value?.nodes.find(n => n.knowledge_key === selectedKey.value) : undefined)
const typeMode = computed(() => overview.value?.target_kind === 'type')
const targets = computed(() => volumeItems(overview.value?.nodes ?? [])
  .filter(node => node.target_kind === 'knowledge' ? node.kind === 'topic'
    : node.kind === (node.target_kind === 'type' || typeMode.value ? 'type' : 'skill')))
const weakShares = computed(() => studentWeakShares(targets.value))
const related = computed(() => !typeMode.value && overview.value && selected.value ? relatedNodes(overview.value, selectedKey.value) : [])
const definitionOpen = ref(false)
const definitionClamped = ref(false)
const keyStepsAll = ref(false)
const openKeyStep = ref('')
const typicalOpen = ref(false)
const openOtherGroups = ref<Set<string>>(new Set())

const typeKeySteps = computed(() => {
  const rows = selected.value?.kind === 'type'
    ? keyStepStats.value?.types[selected.value.knowledge_key] ?? []
    : []
  return rows.filter(step => step.observed > 0).slice().sort((a, b) => b.rate - a.rate)
})
const visibleTypeKeySteps = computed(() => keyStepsAll.value ? typeKeySteps.value : typeKeySteps.value.slice(0, 5))
const observedSteps = computed(() => {
  if (!open.value || props.origin !== 'overview') return []
  const names = new Map<string, string>()
  for (const items of Object.values(keyStepStats.value?.step_mastery ?? {})) {
    for (const step of items) {
      if (step.events.some(e => e.type_keys.includes(selectedKey.value))) names.set(step.key, step.name)
    }
  }
  return [...names]
})
const chainOpen = ref(false)
const hasChain = computed(() => selected.value?.kind === 'type' && keyStepStats.value
  && typeBranches(keyStepStats.value, selected.value.knowledge_key).length > 0)
const studentNames = computed(() => new Map(
  (overview.value?.students ?? []).map(s => [s.student_id, s.student_name])))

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
      range: low === undefined ? '' : low === high ? formatPercent(low) : `${formatPercent(low)}–${formatPercent(high)}`,
    }
  }).sort((a, b) => a.min - b.min)
})

function toggleOtherGroup(key: string): void {
  const next = new Set(openOtherGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  openOtherGroups.value = next
}


watch([open, () => props.targetKey], () => { relatedKey.value = '' })
watch(selected, () => {
  if (drawer.value) drawer.value.scrollTop = 0
  definitionOpen.value = false
  definitionClamped.value = false
  void nextTick(measureDefinitionClamp)
  keyStepsAll.value = false
  chainOpen.value = false
  openKeyStep.value = ''
  typicalOpen.value = false
  openOtherGroups.value = new Set()
}, { immediate: true })

function saveScope() {
  saveEvidenceScope(semesterEvidenceQuery(scope.value, props.volumeId))
}
function train(node: TrainingOverviewNode) {
  const student_ids = node.students.filter(s => s.tier === 'weak').map(s => s.student_id)
  if (!student_ids.length || (node.kind !== 'skill' && node.kind !== 'type' && node.target_kind !== 'knowledge')) return
  saveEvidenceScope(semesterEvidenceQuery({ mode: 'selected', student_ids }, props.volumeId))
  presetFocusedTraining({ targetKeys: [node.knowledge_key], rangeKeys: node.section_key ? [node.section_key] : [] })
  open.value = false
  void router.push({ name: 'training', query: { mode: 'setup' } })
}
function questions(node: TrainingOverviewNode) {
  saveScope()
  void router.push({ name: 'student-evidence', params: { studentId: 'group' },
    query: { mode: 'questions', knowledge: node.knowledge_key, klabel: node.display_name,
      from: props.origin, returnTo: route.fullPath } })
}
const typicalQuestion = ref<AssemblyQuestion | null>(null)
const typicalState = ref<'loading' | 'ready' | 'error'>('loading')
const typicalRetry = ref(0)
let typicalRequest = 0
watch([() => showExample.value ? selected.value?.typical_question?.bank_question_id : null, typicalRetry], async ([id]) => {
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
</script>

<template>
  <Sheet v-model:open="open">
    <SheetContent class="type-mastery-sheet" :aria-describedby="undefined">
      <SheetHeader>
        <span v-if="selected" class="mastery-map-type">
          {{ selected.kind === 'skill' ? '关键步骤' : selected.kind === 'type' ? '题型' : '知识点' }}
        </span>
        <SheetTitle as="h2">{{ selected ? shortNodeName(selected) : '题型学情' }}</SheetTitle>
        <p v-if="selected && overview" class="overview-location">属于 {{ nodeLocation(selected, overview.nodes) }}</p>
        <span v-if="classes.length" class="type-mastery-scope">{{ classes.join('、') }}</span>
      </SheetHeader>
      <div ref="drawer" class="mastery-map-drawer">
        <StatePanel v-if="scopeClassIds?.length === 0" kind="empty" title="请先选择班级" />
        <StatePanel v-else-if="!volumeId" kind="empty" title="请先选择教材册" />
        <template v-else>
          <FeedbackBanner v-if="publicationPending || loadState === 'stale-error'" tone="warning"
            :title="publicationPending ? '学情统计待发布，可稍后更新。' : '当前显示上次成功读取的结果。'"
            action-label="更新学情" @action="refresh" />
          <StatePanel v-if="loadState === 'error'" kind="error" title="学情暂时无法读取" retry-label="重新读取" @retry="refresh" />
          <StatePanel v-else-if="!overview && !publicationPending" kind="loading" title="正在读取学情…" />
          <StatePanel v-else-if="overview && !selected" kind="empty" title="当前范围没有此题型的学情" />
          <template v-else-if="selected && overview">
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
            <section v-if="observedSteps.length" class="drawer-key-steps">
              <h3>相关步骤</h3>
              <div class="student-tier-chips">
                <RouterLink v-for="[key, name] in observedSteps" :key="key" class="student-tier-chip"
                  :to="{ name: 'knowledge-overview', query: { view: 'steps', step: key, type: selectedKey } }">{{ name }}</RouterLink>
              </div>
            </section>
            <section v-if="selected.kind === 'type' && (typeKeySteps.length || hasChain)" class="drawer-key-steps" data-testid="drawer-key-steps">
              <h3>卡在哪一步<button v-if="hasChain" type="button" class="drawer-inline-toggle app-text-action" data-testid="type-chain-open" @click="chainOpen = true">看失分根因</button></h3>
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
                          <button v-for="student in step.repeated_students" :key="student.student_id" type="button" class="student-tier-chip" :title="`打开 ${student.student_name} 的卡点链路并定位到此关键步骤`" @click="openStudentStuckChain(student.student_id, step.key)">{{ student.student_name }}</button>
                        </div>
                      </template>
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
            <StatePanel v-else-if="selected.kind === 'type' && keyStepState === 'loading'" kind="loading" compact title="正在汇总关键步骤…" />
            <StatePanel v-else-if="selected.kind === 'type' && keyStepState === 'error'" kind="error" compact title="关键步骤暂时无法读取" retry-label="重新读取" @retry="refresh" />
            <p v-if="selected.kind === 'type'" class="drawer-section-label">优先补弱和明显薄弱学生（姓名旁为考试得分率）</p>
            <StudentTierChips :origin="origin" :return-to="route.fullPath" @open-student="saveScope" :node="selected" :students="overview.students" :weak-shares="weakShares" :focus-only="selected.kind === 'type'" />
            <section v-if="showExample && selected.typical_question" class="mastery-map-typical question-surface">
              <header class="question-heading">
                <strong class="question-number">典型题 · 第 {{ questionParent(selected.typical_question.question_label) }} 题</strong>
                <span class="question-meta">本班得分率 <b>{{ formatPercent(selected.typical_question.class_rate) }}</b></span>
                <div v-if="typicalQuestion" class="question-actions">
                  <QuestionAnswerPreview :key="typicalQuestion.id" caption="答案" :question="typicalQuestion"
                    :title="`典型题 · ${sessionShortName(selected.typical_question.session_name)}`" />
                </div>
              </header>
              <p class="mastery-map-typical-lead">{{ sessionShortName(selected.typical_question.session_name) }} · 本班考过的这类题中得分率最低的一道</p>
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
                    {{ group.session }} 第{{ group.parent }}题 · {{ group.items.length }} 个小问<span v-if="group.range"> · 得分率 {{ group.range }}</span>
                  </button>
                  <Transition name="fx-disclosure">
                    <ul v-if="openOtherGroups.has(group.key)" class="drawer-other-group__items"><li v-for="item in group.items" :key="`${item.session_name}|${item.question_label}`">{{ item.session_name }} 第{{ item.question_label }}题 · 得分率 {{ formatPercent(item.class_rate) }}</li></ul>
                  </Transition>
                </div>
              </template>
            </section>
            <section v-if="!typeMode && related.length" class="mastery-map-related"><h3>{{ selected.kind === 'skill' ? '相关知识点' : '相关关键步骤' }}</h3>
              <button v-for="item in related" :key="item.node.knowledge_key" type="button" @click="relatedKey = item.node.knowledge_key">
                <i :class="`rate-${rateBand(nodeMastery(item.node))}`" /><span><strong>{{ shortNodeName(item.node) }}</strong><small>掌握度 {{ formatPercent(nodeMastery(item.node)) }} · 明显薄弱 {{ item.node.distribution.weak }} 人 · {{ item.association.basis === 'same_part' ? `同一小问 ${item.association.same_part_question_count} 题` : `仅同题出现 ${item.association.question_count} 题（虚线）` }}</small></span>
              </button>
              <p>关联来自题库里同时考查两者的题目，不代表两者掌握度相同。</p>
            </section>
          </template>
        </template>
      </div>
      <TypeStuckChainDialog v-if="selected && keyStepStats && hasChain" v-model:open="chainOpen" :type-name="shortNodeName(selected)"
        :stats="keyStepStats" :type-key="selected.knowledge_key" :student-names="studentNames" @student="openStudentStuckChain" />
    </SheetContent>
  </Sheet>
</template>

<style>
[data-slot="sheet-content"].type-mastery-sheet {
  width: min(500px, 100vw); max-width: 100%; gap: 0; overflow: hidden;
}
.type-mastery-sheet [data-slot="sheet-header"] {
  padding: var(--space-4) 48px var(--space-3) var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle); overflow: auto; max-height: 35vh;
  align-items: flex-start; overflow-wrap: anywhere;
}
.type-mastery-scope {
  color: var(--color-accent); background: var(--color-bg-selected);
  border-radius: var(--radius-sm); font-size: var(--font-size-caption); padding: 2px 8px;
}
.type-mastery-sheet .mastery-map-drawer {
  position: static; flex: 1; min-height: 0; max-height: none; width: 100%; z-index: auto;
  padding: var(--space-4); border: 0; border-radius: 0; box-shadow: none;
}
</style>
