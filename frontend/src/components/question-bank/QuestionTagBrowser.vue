<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { ChevronDown, X } from '@lucide/vue'
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue'
import { examPickerKey } from '../../composables/useSessionSwitch'
import { useRoute, useRouter } from 'vue-router'
import { knowledgeLeafLabel, questionBankApi, type QuestionBankFacets, type QuestionBankFilters, type QuestionSkillIndex } from '../../api/question-bank'
import { tagFacets } from './entry-reads'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import { useQuestionBankStore } from '../../stores/question-bank'
import { TAG_DIMENSIONS, chapterLabel, migrateTagQuery, normalizeChapters, parseTagSelection, selectionQuery, toggleChapter, type TagDimensionKey, type TagSelection } from './question-tag-filters'
import { initialFilters, sourceTypes, type SourceType, type TagPosition } from './question-tag-filters'
import QuestionChapterTree from './QuestionChapterTree.vue'
import PaperTags from './PaperTags.vue'
import { paperExamYear, paperFullTitle, paperKind, paperShortName } from './paper-labels'
import OverviewScopeBar from '../knowledge-overview/OverviewScopeBar.vue'
import QuestionTagBar from './QuestionTagBar.vue'
import DifficultyRangeFilter from './DifficultyRangeFilter.vue'
import EssayTaskFilter from './EssayTaskFilter.vue'
import QuestionSortControl from './QuestionSortControl.vue'
import QuestionLedger from './QuestionLedger.vue'
import { captureList, restoreList } from './question-navigation'
import QuestionRestoreNotice from './QuestionRestoreNotice.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import '../../styles/knowledge-overview.css'

const props = defineProps<{ index: QuestionSkillIndex | null; loading: boolean; error: string; position?: TagPosition }>()
const emit = defineEmits<{ retry: []; upload: [] }>()
const bank = useQuestionBankStore()
const scope = useCurriculumScopeStore()
const examPicker = inject(examPickerKey, ref(false))
const mastery = useMasteryOverviewStore()
const route = useRoute()
const router = useRouter()
const selection = computed(() => parseTagSelection(route.query))
const selectionKey = computed(() => JSON.stringify(selection.value))
const layout = ref<HTMLElement | null>(null)
const results = ref<HTMLElement | null>(null)
const notice = ref('')
const sourcePopover = ref<HTMLDetailsElement | null>(null)
const sourceSearchInput = ref<HTMLInputElement | null>(null)
const sourceSearch = ref('')
const facets = ref<QuestionBankFacets | null>(null)
const facetsPending = ref(false)
const typeNames = ref(new Map<string, string>())
const facetsError = ref('')
const filters = reactive(props.position?.filters ?? initialFilters())
const dimension = ref<TagDimensionKey>(props.position?.dimension ?? 'typeKeys')
const stemSearch = ref<HTMLInputElement | null>(null)
const cleared = ref<{ filters: ReturnType<typeof initialFilters>; tags: TagSelection }>()
const chapterList = () => layout.value?.querySelector<HTMLElement>('.qb-chapter-options')
let resume = props.position
function capture(): TagPosition {
  return {
    filters: structuredClone(toRaw(filters)), dimension: dimension.value,
    pending: Boolean(timer), page: timer ? 1 : (bank.appliedFilters.page ?? 1),
    ...captureList(timer ? null : results.value), chapterTop: chapterList()?.scrollTop ?? 0,
  }
}
defineExpose({ capture })
const essayEnabled = computed(() => filters.questionTypes.includes('解答题'))
const volumeLabel = computed(() => {
  const volume = scope.selectedVolume
  return volume ? `${volume.grade}${volume.semester.startsWith('上') ? '上册' : volume.semester.startsWith('下') ? '下册' : ''}` : ''
})
const chapters = computed(() => props.index?.chapters ?? [])
const duplicateCount = computed(() => bank.questions.reduce((count, question) => count + (question.duplicate_members?.length ?? 0), 0))
const referenceActive = ref(false)
function refreshReferenceActive() {
  void bank.loadExamReference().then(profile => {
    referenceActive.value = profile.active
    // 参考卷取消星标后同型筛选没有结果来源，一并清掉避免隐藏条件残留。
    if (!profile.active) filters.sameType = false
  }).catch(() => {})
}
const sourcePapers = computed(() => bank.papers.filter(paper => paper.curriculum_volume_id === scope.selectedVolumeId || paper.is_entrance_exam))
const filteredSourcePapers = computed(() => {
  const needle = sourceSearch.value.trim().toLowerCase()
  return sourcePapers.value.filter(paper => !needle || (paper.title ?? '').toLowerCase().includes(needle))
})
const sourcePaperId = computed(() => filters.source.kind === 'paper' ? filters.source.id : null)
const selectedSourceTypes = computed(() => filters.source.kind === 'types' ? filters.source.types : [])
const hasSourceFilter = computed(() => sourcePaperId.value !== null || selectedSourceTypes.value.length > 0)
const hasLocalFilters = computed(() => Boolean(filters.keyword || filters.questionTypes.length
  || hasSourceFilter.value || filters.progress || filters.criteriaReview || filters.tagStatus !== 'all'
  || filters.sameType || filters.difficultyMin !== 1 || filters.difficultyMax !== 10))
const hasFilters = computed(() => hasLocalFilters.value || chips.value.length > 0)
const moreCount = computed(() => Number(filters.criteriaReview) + Number(filters.tagStatus !== 'all')
  + Number(filters.questionSort !== 'newest') + Number(filters.questionTypes.includes('多选题') && !filters.questionTypes.includes('选择题')))
const sourcePaper = computed(() => sourcePapers.value.find(paper => paper.id === sourcePaperId.value))
const sourceSummary = computed(() => {
  const paper = sourcePaper.value
  if (!paper) return '指定试卷…'
  const name = paperShortName(paper)
  const kind = paperKind(paper)?.label
  return [paperExamYear(paper), kind && !name.includes(kind) ? kind : null, name].filter(Boolean).join(' ')
})
const singleType = computed(() => selection.value.typeKeys.length === 1 ? props.index?.types?.find(type => type.value === selection.value.typeKeys[0]) : undefined)
function tagLabel(key: TagDimensionKey, value: string): string {
  if (key === 'typeKeys') return knowledgeLeafLabel(typeNames.value.get(value) || props.index?.types?.find(type => type.value === value)?.label || value).replace(/^题型[·：:]\s*/, '')
  return key === 'knowledgePoints' ? knowledgeLeafLabel(value) : value
}
const legacyLabel = (key: string) => chapters.value.flatMap(chapter => [...chapter.cross_section_skills, ...chapter.sections.flatMap(section => section.skills)]).find(skill => skill.stable_key === key)?.display_name ?? key
const chips = computed(() => [
  ...selection.value.sections.map(value => ({ key: 'sections' as const, value, label: `章节：${chapterLabel(chapters.value, value)}` })),
  ...TAG_DIMENSIONS.flatMap(dimension => selection.value[dimension.key].map(value => ({ key: dimension.key, value, label: `${dimension.label}：${tagLabel(dimension.key, value)}` }))),
  ...selection.value.legacySkills.map(value => ({ key: 'legacySkills' as const, value, label: `关键步骤：${legacyLabel(value)}（旧链接）` })),
])
function writeSelection(next: TagSelection) {
  bank.clearSelection()
  const query = { ...route.query }
  delete query.question
  void router.replace({ query: selectionQuery(query, next) })
}
function toggleTag(key: TagDimensionKey, value: string) {
  notice.value = ''
  const current = selection.value[key]
  writeSelection({ ...selection.value, [key]: current.includes(value) ? current.filter(item => item !== value) : [...current, value] })
}
function removeChip(key: keyof TagSelection, value: string) {
  notice.value = ''
  writeSelection({ ...selection.value, [key]: selection.value[key].filter(item => item !== value) })
}
function chooseChapters(values: string[]) {
  notice.value = ''
  writeSelection({ ...selection.value, sections: normalizeChapters(chapters.value, values) })
}
function clearConditions() {
  notice.value = ''
  cleared.value = { filters: structuredClone(toRaw(filters)), tags: selection.value }
  Object.assign(filters, initialFilters(), { collapse: filters.collapse })
  writeSelection(parseTagSelection({}))
  stemSearch.value?.focus({ preventScroll: true })
}
function undoClear() {
  if (!cleared.value) return
  notice.value = ''
  Object.assign(filters, toRaw(cleared.value.filters))
  writeSelection(cleared.value.tags)
  cleared.value = undefined
  stemSearch.value?.focus({ preventScroll: true })
}
function resetSourceSearch() {
  sourceSearch.value = ''
  sourceSearchInput.value?.focus()
}
let focusResult = false
function jumpToResult() {
  if (timer || bank.listState === 'loading') {
    focusResult = true
    if (timer) {
      void bank.selectQuestion(null)
      void reload()
    }
    return
  }
  if (bank.listState !== 'ready') return
  const title = results.value?.querySelector<HTMLElement>('.qb-question-list .qb-inline-card__title')
  title?.focus({ preventScroll: true })
  title?.closest('.qb-question-card')?.scrollIntoView({ block: 'start' })
}
function requestFilters(): QuestionBankFilters {
  const picked = selection.value
  return { page: 1, pageSize: 20, includeSkills: true, scopeMode: 'primary',
    curriculumVolumeIds: scope.selectedVolumeId ? [scope.selectedVolumeId] : [], curriculumSections: [...picked.sections], skillKeys: [...picked.legacySkills],
    typeKeys: [...picked.typeKeys], knowledgePoints: [...picked.knowledgePoints], abilities: [...picked.abilities], thoughts: [...picked.thoughts],
    methods: [...picked.methods], models: [...picked.models], specialTypes: [...picked.specialTypes], errorPatternCategories: [...picked.errorPatternCategories],
    essayTerms: essayEnabled.value ? filters.essayTerms : [],
    essayMode: filters.essayMode, keyword: filters.keyword, questionTypes: [...filters.questionTypes], difficultyMin: filters.difficultyMin, difficultyMax: filters.difficultyMax,
    paperIds: sourcePaperId.value === null ? [] : [sourcePaperId.value], collapseDuplicates: filters.collapse, teachingProgressChapter: filters.progress,
    tagStatus: filters.tagStatus, criteriaNeedsReview: filters.criteriaReview, sort: filters.questionSort,
    examSameType: filters.sameType, examTypes: [...selectedSourceTypes.value] }
}
let facetController: AbortController | null = null
let questionReadVersion: number | undefined
let timer: ReturnType<typeof setTimeout> | undefined
let lastChapterKey: string | undefined
let lastQuery = ''
let pruneOnRead = false
async function reload() {
  clearTimeout(timer)
  timer = undefined
  if (!scope.selectedVolumeId || !props.index || (route.query.tab && route.query.tab !== 'tag' && route.query.tab !== 'skill')) return
  const migration = migrateTagQuery(route.query, props.index)
  if (migration.changed) {
    if (migration.notice) notice.value = migration.notice
    await router.replace({ query: migration.query })
    return
  }
  const chapterKey = JSON.stringify(selection.value.sections)
  if (lastChapterKey !== undefined && chapterKey !== lastChapterKey) pruneOnRead = true
  lastChapterKey = chapterKey
  const next = requestFilters()
  const position = resume
  const query = JSON.stringify(next)
  const changed = lastQuery !== query
  const initialPage = !lastQuery
  lastQuery = query
  if (position) next.page = position.page
  else if (!changed) next.page = bank.appliedFilters.page ?? 1
  const reading = bank.loadQuestions(next)
  questionReadVersion = bank.questionReadVersion
  void reading.then(() => nextTick(() => {
    const pane = results.value
    if (!pane || controller.signal.aborted) return
    if (focusResult) {
      focusResult = false
      if (stemSearch.value === document.activeElement) return jumpToResult()
    }
    if (position) {
      resume = undefined
      restoreList(pane, position)
      chapterList()?.scrollTo({ top: position.chapterTop })
    } else if (!initialPage && changed && !bank.selectedQuestionId && !pane.querySelector('.qb-essay-task-filter[open]')) {
      pane.scrollTo({ top: 0 })
    }
  }))
  facetController?.abort()
  const controller = new AbortController()
  facetController = controller
  facetsPending.value = true
  facetsError.value = ''
  try {
    const result = tagFacets.take(next) ?? await tagFacets.read(controller.signal, next)
    if (controller.signal.aborted) return
    const names = new Map<string, string>()
    for (const item of result.task_types ?? []) if (item.label) names.set(item.value, item.label)
    // 筛选到零题时，已选题型仍保留上次读到的中文名称。
    for (const value of selection.value.typeKeys) {
      const name = typeNames.value.get(value)
      if (name && !names.has(value)) names.set(value, name)
    }
    typeNames.value = names
    facets.value = result
    if (pruneOnRead) {
      const chapterFacets = selection.value.typeKeys.length || selection.value.knowledgePoints.length
        ? await questionBankApi.listFacets({ curriculumVolumeIds: next.curriculumVolumeIds,
          curriculumSections: next.curriculumSections, scopeMode: 'primary', difficultyMin: 1,
          difficultyMax: 10, collapseDuplicates: filters.collapse, tagStatus: 'all' }, controller.signal)
        : result
      if (controller.signal.aborted) return
      pruneOnRead = false
      const typeCounts = new Map(chapterFacets.task_types?.map(item => [item.value, item.count]) ?? [])
      const knowledgeCounts = new Map(chapterFacets.knowledge_points.map(item => [item.value, item.count]))
      const droppedTypes = selection.value.typeKeys.filter(value => !(typeCounts.get(value) ?? 0))
      const droppedKnowledge = selection.value.knowledgePoints.filter(value => !(knowledgeCounts.get(value) ?? 0))
      if (droppedTypes.length || droppedKnowledge.length) {
        notice.value = `已去掉在所选章节里没有题的条件：${[...droppedTypes.map(value => tagLabel('typeKeys', value)), ...droppedKnowledge.map(knowledgeLeafLabel)].join('、')}`
        writeSelection({ ...selection.value, typeKeys: selection.value.typeKeys.filter(value => !droppedTypes.includes(value)), knowledgePoints: selection.value.knowledgePoints.filter(value => !droppedKnowledge.includes(value)) })
      }
    }
  } catch { if (!controller.signal.aborted) facetsError.value = '题数暂时无法读取' }
  finally { if (!controller.signal.aborted) facetsPending.value = false }
}
watch([
  selectionKey, () => props.index, () => bank.readRevision, () => route.query.tab,
  // 旧位置清理后筛选值可能不变，仍需接着读取题目与题数。
  () => route.query.tagDim, () => route.query.tag, () => route.query.section,
  () => route.query.scope, () => route.query.topic,
], () => {
  if (!resume && lastChapterKey === undefined) bank.clearSelection()
  refreshReferenceActive()
  void reload()
}, { immediate: true })
watch(selectionKey, () => {
  bank.clearSelection()
  if (chips.value.length) cleared.value = undefined
})
watch(filters, () => {
  focusResult = false
  if (hasLocalFilters.value || moreCount.value) cleared.value = undefined
  resume = undefined
  bank.clearSelection()
  facetController?.abort()
  facetsPending.value = true
  clearTimeout(timer)
  timer = setTimeout(() => {
    void bank.selectQuestion(null)
    void reload()
  }, 250)
})
function toggleChoice() {
  if (filters.questionTypes.some(type => /选择/.test(type))) filters.questionTypes = filters.questionTypes.filter(type => !/选择/.test(type))
  else filters.questionTypes.push('选择题', '多选题')
}
watch(essayEnabled, included => {
  if (!included) filters.essayTerms = []
})
function toggleAnswerType(value: string) {
  filters.questionTypes = filters.questionTypes.includes(value) ? filters.questionTypes.filter(type => type !== value) : [...filters.questionTypes, value]
}
function fitPopover(event: Event) {
  const popover = event.target
  if (!(popover instanceof HTMLDetailsElement) || !popover.open || !results.value) return
  const bottom = results.value.getBoundingClientRect().bottom
  let available = bottom - popover.getBoundingClientRect().bottom - 12
  if (available < 220) {
    results.value.scrollTop += 220 - available
    available = bottom - popover.getBoundingClientRect().bottom - 12
  }
  popover.style.setProperty('--qb-filter-space', Math.max(160, available) + 'px')
}
function onSourceToggle(event: Event) {
  if (!sourcePopover.value?.open) return
  fitPopover(event)
  if (bank.papersState === 'idle') void bank.loadPapers()
  void nextTick(() => sourceSearchInput.value?.focus())
}
function chooseSource(paperId: number | null) {
  filters.source = paperId === null ? { kind: 'types', types: [] } : { kind: 'paper', id: paperId }
  sourceSearch.value = ''
  if (sourcePopover.value) { sourcePopover.value.open = false; sourcePopover.value.querySelector<HTMLElement>('summary')?.focus() }
}
function toggleSourceType(type: SourceType) {
  const current = selectedSourceTypes.value
  filters.source = { kind: 'types', types: current.includes(type) ? current.filter(value => value !== type) : [...current, type] }
}
function selectPage(checked: boolean) { bank.selectCurrentPage(checked) }
function closePopovers(event: PointerEvent | KeyboardEvent) {
  if (event instanceof KeyboardEvent && (event.key !== 'Escape' || event.defaultPrevented)) return
  if (event.target instanceof Element && event.target.closest('.t-select__dropdown, .t-popup__content, [role="dialog"]')) return
  for (const popover of layout.value?.querySelectorAll<HTMLDetailsElement>('details.qb-label-popover[open]') ?? []) {
    if (event.type === 'pointerdown' && event.target instanceof Node && popover.contains(event.target)) continue
    popover.open = false
    if (event instanceof KeyboardEvent) { popover.querySelector<HTMLElement>('summary')?.focus(); event.preventDefault(); break }
  }
}
onMounted(() => { document.addEventListener('pointerdown', closePopovers); document.addEventListener('keydown', closePopovers) })
onBeforeUnmount(() => {
  if (questionReadVersion !== undefined) bank.cancelQuestionRead(questionReadVersion)
  clearTimeout(timer); facetController?.abort()
  document.removeEventListener('pointerdown', closePopovers); document.removeEventListener('keydown', closePopovers)
})
</script>

<template>
  <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="选择学期后，可按章节、题型或知识点找题。">
    <template #actions><AppButton @click="examPicker = true">选择教学学期</AppButton></template>
  </StatePanel>
  <StatePanel v-else-if="loading && !index" kind="loading" title="正在读取题目…" />
  <StatePanel v-else-if="error && !index" kind="error" :title="error" retry-label="重新加载" @retry="emit('retry')" />
  <div v-else-if="index" ref="layout" class="qb-tag-layout">
    <aside class="qb-chapter-pane qb-browse-pane">
      <QuestionChapterTree :chapters="index.chapters" :counts="facets?.primary_sections ?? null" :selection="selection.sections" :error="facetsError"
        :overview-nodes="mastery.overview?.nodes ?? []" :overview-state="mastery.loadState"
        @exclusive="chooseChapters([$event])" @toggle="chooseChapters(toggleChapter(chapters, selection.sections, $event))" @all="chooseChapters([])" @retry="reload">
        <template #scope>
          <div class="qb-chapter-overview-scope">
            <OverviewScopeBar />
            <p v-if="mastery.loadState === 'idle' || mastery.loadState === 'loading'" class="qb-chapter-evidence-note" role="status">正在读取班级学情…</p>
            <FeedbackBanner v-else-if="mastery.loadState === 'error' || mastery.loadState === 'stale-error'" role="status" tone="warning"
              :description="mastery.loadState === 'stale-error' ? '显示上次学情，本次刷新失败。' : mastery.errorMessage || '班级学情暂时无法读取。'"
              action-label="重试学情" @action="mastery.refresh(scope.selectedVolumeId)" />
          </div>
        </template>
      </QuestionChapterTree>
    </aside>
    <main ref="results" class="qb-tag-results qb-question-pane qb-browse-pane">
      <section class="qb-tag-panel" aria-label="筛选题目">
        <FeedbackBanner v-if="error" tone="warning" description="题目统计更新失败，当前显示上次的统计。" action-label="重试" @action="emit('retry')" />
        <QuestionTagBar v-model:active="dimension" :index="index" :volume-label="volumeLabel" :facets="facets" :type-names="typeNames" :selection="selection" :error="facetsError" @toggle="toggleTag" @clear="writeSelection({ ...selection, [$event]: [] })" @retry="reload" />
        <FeedbackBanner v-if="notice" role="status" tone="warning" :description="notice" />
        <div v-if="chips.length" class="qb-selected-conditions">
          <small>已选</small>
          <div class="app-selected-strip qb-selected-conditions__chips">
            <span v-for="chip in chips" :key="`${chip.key}:${chip.value}`" class="qb-selected-chip" :class="{ 'is-legacy': chip.key === 'legacySkills' }">
              {{ chip.label }}<AppIconButton size="compact" type="button" :label="`删除${chip.label}`" @click="removeChip(chip.key, chip.value)"><X :size="16" aria-hidden="true" /></AppIconButton>
            </span>
          </div>
          <details v-if="singleType" :key="singleType.value" class="qb-label-popover qb-type-knowledge fx-disclosure-popover">
            <summary>常涉及的知识点<ChevronDown class="qb-caret" aria-hidden="true" /></summary>
            <div>
              <small>按主题型题目统计</small>
              <p v-for="point in singleType.common_knowledge_points" :key="point.key">{{ point.label }} · {{ point.question_count }} / {{ singleType.count }} 题</p>
            </div>
          </details>
        </div>
        <div class="qb-permanent-filters">
          <div class="qb-filter-row"><small>作答形式</small><div class="qb-type-chips">
            <button type="button" class="qb-filter-chip" :class="{ 'is-active': !filters.questionTypes.length }" :aria-pressed="!filters.questionTypes.length" @click="filters.questionTypes = []">全部</button>
            <button type="button" class="qb-filter-chip" :class="{ 'is-active': filters.questionTypes.some(type => /选择/.test(type)) }" :aria-pressed="filters.questionTypes.some(type => /选择/.test(type))" @click="toggleChoice">选择</button>
            <button v-for="type in ['填空题', '解答题']" :key="type" type="button" class="qb-filter-chip" :class="{ 'is-active': filters.questionTypes.includes(type) }" :aria-pressed="filters.questionTypes.includes(type)" @click="toggleAnswerType(type)">{{ type.slice(0, 2) }}</button>
            <EssayTaskFilter :enabled="essayEnabled" :facets="facets?.essay_terms" :facets-pending="facetsPending" :facets-error="Boolean(facetsError)" @toggle="fitPopover" @retry="reload"
              v-model:mode="filters.essayMode" v-model:terms="filters.essayTerms" />
          </div></div>
          <div class="qb-filter-row"><small>难度</small><DifficultyRangeFilter v-model:min="filters.difficultyMin" v-model:max="filters.difficultyMax" compact /></div>
          <div v-if="referenceActive" class="qb-filter-row"><small>参照</small>
            <button type="button" class="qb-filter-chip" :class="{ 'is-active': filters.sameType }" :aria-pressed="filters.sameType" @click="filters.sameType = !filters.sameType">深圳同型</button>
          </div>
          <div class="qb-filter-row"><small>来源</small>
            <button type="button" class="qb-filter-chip" :class="{ 'is-active': !hasSourceFilter }" :aria-pressed="!hasSourceFilter" @click="chooseSource(null)">全部</button>
            <button v-for="type in sourceTypes" :key="type" type="button" class="qb-filter-chip" :class="{ 'is-active': selectedSourceTypes.includes(type) }" :aria-pressed="selectedSourceTypes.includes(type)" @click="toggleSourceType(type)"><i v-if="type === '中考'" class="qb-entrance-swatch" aria-hidden="true"></i>{{ type === '中考' ? '中考真题' : type }}</button>
            <details ref="sourcePopover" class="qb-label-popover qb-source-filter fx-disclosure-popover" @toggle="onSourceToggle"><summary :title="sourcePaper ? paperFullTitle(sourcePaper) : undefined"><span class="qb-source-summary">{{ sourceSummary }}</span><ChevronDown class="qb-caret" aria-hidden="true" /></summary><div>
              <input ref="sourceSearchInput" v-model="sourceSearch" type="search" class="app-input" aria-label="筛选来源" placeholder="筛选来源">
              <button type="button" class="qb-source-row app-choice-mark" :class="{ 'is-active': !hasSourceFilter }" :aria-pressed="!hasSourceFilter" @click="chooseSource(null)">全部来源</button>
              <StatePanel v-if="bank.papersState === 'loading' && !sourcePapers.length" compact kind="loading" title="正在读取来源…" />
              <StatePanel v-else-if="bank.papersState === 'error'" compact kind="error" title="试卷来源暂时无法读取" retry-label="重试" @retry="bank.loadPapers()" />
              <StatePanel v-else-if="!filteredSourcePapers.length" compact kind="empty" :title="sourceSearch ? '没有匹配的试卷' : '当前范围没有试卷'">
                <template v-if="sourceSearch" #actions><AppButton variant="ghost" size="small" @click="resetSourceSearch">清空搜索</AppButton></template>
              </StatePanel>
              <div v-else class="qb-source-list">
                <button v-for="paper in filteredSourcePapers" :key="paper.id" type="button" class="qb-source-row app-choice-mark"
                  :class="{ 'is-active': sourcePaperId === paper.id }" :aria-pressed="sourcePaperId === paper.id"
                  :title="paperFullTitle(paper)" :aria-label="`${paperFullTitle(paper)} · ${paper.question_count} 题`" @click="chooseSource(paper.id)">
                  <span class="qb-source-row__name">{{ paperShortName(paper) }}</span><PaperTags :paper="paper" /><small>{{ paper.question_count }} 题</small>
                </button>
              </div>
            </div></details>
          </div>
        </div>
        <div class="qb-filter-line qb-tag-bottom">
          <input ref="stemSearch" v-model="filters.keyword" type="search" class="app-input qb-stem-search" aria-label="搜题干" placeholder="搜题干" @keydown.enter="!$event.isComposing && jumpToResult()">
          <label class="qb-progress-filter">教学进度<TSelect v-select-input v-model="filters.progress" class="app-select" aria-label="教学进度"><TOption value="" label="不限" /><TOption v-for="chapter in scope.selectedVolume?.chapters ?? []" :key="chapter.id" :value="chapter.id" :label="'已学到' + (chapter.label)" /></TSelect></label>
          <TCheckbox class="qb-duplicate-toggle" :class="{ 'is-active': filters.collapse }" v-model="filters.collapse">折叠重复题</TCheckbox>
          <details class="qb-label-popover qb-more-filter fx-disclosure-popover" @toggle="fitPopover"><summary>更多<span v-if="moreCount">{{ moreCount }}</span><ChevronDown class="qb-caret" aria-hidden="true" /></summary><div>
            <label>标签完整度<TSelect v-select-input v-model="filters.tagStatus" class="app-select"><TOption value="all" label="全部" /><TOption value="tagged" label="完整" /><TOption value="untagged" label="待完善" /></TSelect></label>
            <TCheckbox v-model="filters.criteriaReview">判定点待审核</TCheckbox><TCheckbox :checked="filters.questionTypes.includes('多选题')" @change="checked => filters.questionTypes = checked ? [...filters.questionTypes, '多选题'] : filters.questionTypes.filter(value => value !== '多选题')" value="多选题">多选题</TCheckbox>
            <QuestionSortControl v-model="filters.questionSort" />
            <TCheckbox :checked="bank.questions.length > 0 && bank.questions.every(question => bank.selectedQuestionIds.includes(question.id))" @change="checked => selectPage(checked)">选择本页</TCheckbox>
          </div></details>
          <AppButton v-if="hasFilters || moreCount" variant="ghost" size="small" @click="clearConditions">清空条件</AppButton>
          <AppButton v-else-if="cleared" variant="ghost" size="small" @click="undoClear">撤销清空</AppButton>
          <span class="qb-result-total" role="status">
            <template v-if="bank.listState === 'ready' || bank.listState === 'empty'">
              {{ hasFilters ? '筛选结果' : '本册试题及相关变式、中考题' }}
              · 共 <b>{{ bank.total }}</b> 题<small v-if="filters.collapse && duplicateCount"> · 本页已折叠 {{ duplicateCount }} 道重复题</small>
            </template>
            <template v-else-if="bank.listState === 'loading'">正在更新题目…</template>
          </span>
          <QuestionRestoreNotice />
        </div>
      </section>
      <StatePanel v-if="bank.listState === 'empty' && hasFilters" compact kind="empty" title="没有同时满足全部条件的题" description="可放宽难度、来源或作答形式，也可以清空条件。" />
      <StatePanel v-else-if="bank.listState === 'empty'" compact kind="empty" title="本册还没有可查看的题目">
        <template #actions><AppButton size="small" @click="emit('upload')">上传试卷</AppButton></template>
      </StatePanel>
      <QuestionLedger v-else selection-in-tray :first-screen="!position" />
    </main>
  </div>
</template>
