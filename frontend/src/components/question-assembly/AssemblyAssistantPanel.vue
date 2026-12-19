<script setup lang="ts">
import { discussionPriority } from '../knowledge-overview/model'
import type { AssemblyLossCounts, AssemblyQuickResult, AssemblySelection } from '../../api/assembly'
import { draftLimit, draftSummary, peerPriority, targetCounts } from './assembly-coverage'
import AssemblyDraftMenu from './AssemblyDraftMenu.vue'
import AssemblyNeedTools from './AssemblyNeedTools.vue'
import AssemblyCandidateSummary from './AssemblyCandidateSummary.vue'
import AssemblyPopover from './AssemblyPopover.vue'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import QuestionBasketButton from '../question-bank/QuestionBasketButton.vue'
import { vSelectInput } from '../../lib/utils'
import { ChevronDown, ChevronRight, CircleAlert, Files } from '@lucide/vue'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import { formatClassName as classLabel } from '../../utils/class-label'
import TSelect from '../design-system/AppSelect.vue'
import ExamReferenceBadge from '../question-bank/ExamReferenceBadge.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import {computed,defineAsyncComponent,nextTick,onBeforeUnmount,onMounted,ref,shallowRef,watch} from 'vue'
import { RouterLink } from 'vue-router'
import { rosterRead } from './entry-reads'
import { ApiError } from '../../api/errors'
import {defaultPaperRules,fetchAssemblyAddability,fetchAssemblyQuickDraft,type AssemblyAddabilityVerdict,type AssemblyExamQuestion,type AssemblyQuestion,type AssemblyContext} from '../../api/assembly'
import {isEntranceQuestion,knowledgeLeafLabel} from '../../api/question-bank'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import {useAssemblyStore} from '../../stores/assembly'
import {useAssemblyAssistantStore} from '../../stores/assembly-assistant'
import {useCurriculumScopeStore} from '../../stores/curriculum-scope'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionBasketDrawer from '../question-bank/QuestionBasketDrawer.vue'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from '../ui/sheet'
import {assemblyBasketOpen} from '../../composables/workspace-dock'
import { useAssemblyEdits } from './assembly-edits'
import { useSheetSections } from './assembly-sheet'
import '../../styles/class-assembly.css'
const props=defineProps<{initialSkill?:string; active?: boolean}>(), emit=defineEmits<{edit:[]; rules:[]}>()
const { edit } = useAssemblyEdits()
const assembly=useAssemblyStore(), assistant=useAssemblyAssistantStore(), curriculum=useCurriculumScopeStore()
const { sheetSections } = useSheetSections()
const paperNumbers = computed(() => new Map(sheetSections.value.flatMap(section => section.questions)
  .map((question, index) => [question.id, index + 1])))
function replacementLabel(id: number) {
  const number = paperNumbers.value.get(id)
  if (number) return `替换第 ${number} 题`
  const index = assembly.draft.order_ids.indexOf(id)
  return index >= 0 ? `替换草稿第 ${index + 1} 题` : '换题'
}
const activePopover = ref('')
const pageController=new AbortController()
const classes=ref<string[]>([]), rosterReady=ref(false), scopeMessage=ref(''), actionMessage=ref('')
const needGroup = ref<NeedGroup>('exam')
const similar=ref(new Map<number,AssemblyQuestion[]>())
const similarPending = ref(new Set<number>())
const similarErrors = ref(new Set<number>())
const rosterError = ref(false)
const quickFilters = [
  ['single_only', '单问精练'], ['shenzhen_only', '深圳考情'], ['entrance_only', '中考真题'],
] as const
const relativeLabels = { '': '相对难度 · 全部', easier: '更基础', similar: '相当', harder: '更难' } as const
const relative = computed({
  get: () => assistant.filters.relative_difficulty ?? '',
  set: value => { assistant.filters.relative_difficulty = value },
})
const hasCandidateFilters = computed(() => Boolean(relative.value || assistant.filters.question_type
  || quickFilters.some(([key]) => assistant.filters[key])))
const gapLabels: Record<string, string> = {
  recent: '近期原题', beyond_progress: '超进度', difficulty: '超难度范围', missing_criteria: '缺训练资料',
  form: '题型不符', relative: '相对难度不符', single: '非单问', shenzhen: '未匹配深圳考情', entrance: '非中考真题',
}
const gapText = computed(() => {
  const summary = assistant.result?.selection_summary
  const gaps = Object.entries(summary?.gap_breakdown ?? {}).filter(([, n]) => n > 0)
    .map(([key, n]) => (gapLabels[key] ?? key) + ' ' + n + ' 题')
  if (summary?.reference_reserved_count) gaps.push('保留深圳参照原题 ' + summary.reference_reserved_count + ' 题')
  if (summary?.similar_folded_count) gaps.push('相似折叠 ' + summary.similar_folded_count + ' 题')
  return gaps.join('、')
})
const actionError = ref(false)
const needChapters=ref<string[]>([]), uncoveredOnly=ref(false), noskillOpen=ref(true), outOpen=ref(false)
const quickBusy=ref(false), blocked=ref<Record<number,string>>({}), replacingId=ref<number|null>(null)
const original=ref<AssemblyQuestion|null>(null), leftList=ref<HTMLElement|null>(null)
const originalOpen = ref(false)
const originalLoadState = ref<'ready' | 'loading' | 'error'>('ready')
const originalReload = ref(0)
const matchingBody=ref<HTMLElement|null>(null)
const activeOriginalKey=ref(''), selectedNoSkillKey=ref(''), selectedOutSkillKey=ref('')
const selectedId=computed(()=>selectedNoSkillKey.value||selectedOutSkillKey.value||assistant.selectedKey)
const promotedQuestions = ref<AssemblyQuestion[]>([])
const basketOpen=assemblyBasketOpen
const rules=computed(()=>typeof assembly.draft.practice_rules==='object' && assembly.draft.practice_rules?assembly.draft.practice_rules:defaultPaperRules())
const draftCeiling = computed(() => draftLimit(assistant.draftMode, rules.value.difficulty_max, assistant.useGlobalLimit))
const targetMetrics = shallowRef<Record<string, AssemblyLossCounts & { max_fit_count?: number }>>({})
const metricState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const hasLossCounts = computed(() => Object.keys(targetMetrics.value).length > 0)
const missingMetric = computed(() => metricState.value === 'loading' ? '计算中'
  : assistant.publicationPending ? '更新中' : '—')
const metricRetry = ref(0)
// 从题库返回时，缓存的目标清单会立即计算已配题数。
const sources = computed(() => assembly.draft.assembly_context?.sources ?? {})
function questionSkills(q: AssemblyQuestion) { return q.skill_keys ?? sources.value[q.id]?.skill_keys ?? [] }
const TypeMasteryDrawer = defineAsyncComponent(() => import('../knowledge-overview/TypeMasteryDrawer.vue'))
const typeDrawerOpen = ref(false)
const typeDrawerKey = ref('')
function inspectType(key: string) {
  typeDrawerKey.value = key
  typeDrawerOpen.value = true
}
const selectedClasses=computed(()=>assistant.filters.class_ids??[]), exams=computed(()=>assistant.examResult?.exams??[])
const allClassesSelected=computed(()=>classes.value.length>0&&classes.value.every(name=>selectedClasses.value.includes(name)))
const someClassesSelected=computed(()=>!allClassesSelected.value&&classes.value.some(name=>selectedClasses.value.includes(name)))
const examQs=computed(()=>exams.value.flatMap(e=>e.questions).filter(q=>q.class_rate!==null))
const failingQs = computed(() => {
  const [minimum, maximum] = assistant.scoreRange
  return examQs.value.filter(q => q.class_rate !== null && q.class_rate >= minimum / 100 && q.class_rate <= maximum / 100)
})

function attemptedLosses(question?: AssemblyExamQuestion) {
  return question?.attempted_loss_student_count ?? 0
}

const byNumber = new Intl.Collator('zh-CN', { numeric: true }).compare
function compareOriginals(left: AssemblyExamQuestion, right: AssemblyExamQuestion) {
  return attemptedLosses(right) - attemptedLosses(left) || right.session_id - left.session_id
    || byNumber(left.question_id, right.question_id)
}
interface SkillItem{key:string;name:string;section:string;chapter:string;related:AssemblyExamQuestion[];minRate:number|null;weak:number|null;strong:number|null;evidence:number|null;causes:{category:string;count:number}[]|null;reasonCounts:ReasonCount[];outOfVolume?:boolean;extra?:boolean}
type NeedGroup = 'exam' | 'extra'
type NeedFold = 'noskill' | 'out'
type NeedSection={key:string;label:string;items:NeedItem[];fold:NeedFold|null}
type NeedItem={kind:'skill';item:SkillItem}|{kind:'question';q:AssemblyExamQuestion}
type ReasonCount=NonNullable<AssemblyExamQuestion['cause_availability']>['unclassified_by_reason'][number]
const CAUSE_REASON_LABELS:Record<ReasonCount['reason'],string>={review:'待复核',carry_forward:'前序步骤连带',positive_only:'仅有正向记录',missing:'暂无可用分类',stale:'归类依据已更新'}
function reasonCounts(questions:AssemblyExamQuestion[]):ReasonCount[]{
 const counts=new Map<ReasonCount['reason'],number>()
 for(const question of questions){
  const reasons=question.cause_availability?.unclassified_by_reason??(question.cause_unclassified_count?[{reason:'missing',count:question.cause_unclassified_count}] satisfies ReasonCount[]:[])
  for(const entry of reasons)if(entry.count)counts.set(entry.reason,(counts.get(entry.reason)??0)+entry.count)
 }
 return [...counts].map(([reason,count])=>({reason,count}))
}
function causeReasonLabel(entry:ReasonCount,questionCount=1){return `${CAUSE_REASON_LABELS[entry.reason]} ${entry.count} ${questionCount>1?'人次':'人'}`}
function causeAvailabilityMessage(question:AssemblyExamQuestion){
 const status=question.cause_availability?.status
 if(status==='stale')return '错因归类已保存，题面、解析或作答资料更新后需核对'
 if(question.cause_unclassified_count&&!question.cause_category_counts?.length&&(!status||status==='missing'))return '暂无可用错因分类'
 return ''
}
const semesterScope = computed(() => !assistant.filters.session_ids?.length && !assistant.filters.chapter_id
  && !assistant.filters.teaching_progress_chapter_id)
const weaknesses = computed(() => (semesterScope.value ? assistant.examResult?.weaknesses : undefined)
  ?? assistant.classWeaknesses ?? [])
const noClassEvidence = computed(() => assistant.examState === 'ready' && !assistant.publicationPending
  && semesterScope.value && !exams.value.length && !weaknesses.value.length && !assistant.filters.target_keys?.length)
const weaknessMap=computed(()=>new Map(weaknesses.value.map(w=>[w.knowledge_key,w])))
const coveredCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const question of assembly.orderedQuestions) {
    for (const key of new Set(questionSkills(question))) counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return counts
})
// Type-enabled releases return question-type targets; legacy releases return skills.
const targetKind=computed(()=>assistant.result?.target_kind??assistant.examResult?.target_kind??'skill')
const targetLabel=computed(()=>targetKind.value==='type'?'题型':targetKind.value==='knowledge'?'知识点':targetKind.value==='mixed'?'训练目标':'关键步骤')
const TYPE_KEY=/^kp_[a-z0-9_]+_t\d{2}$/
const isTargetKey=(key:string)=>targetKind.value==='type'?TYPE_KEY.test(key):targetKind.value==='knowledge'?key.startsWith('kp_')&&!TYPE_KEY.test(key):targetKind.value==='mixed'?key.startsWith('kp_')||key.startsWith('sk_'):key.startsWith('sk_')
const skillItems=computed<SkillItem[]>(()=>{
 const bySkill=new Map<string,AssemblyExamQuestion[]>()
 for(const q of failingQs.value)for(const key of q.skill_keys){
  const group=bySkill.get(key)
  if(group)group.push(q)
  else bySkill.set(key,[q])
 }
 return[...bySkill].map(([key,related])=>{
  related.sort(compareOriginals)
  const w=weaknessMap.value.get(key),merged=new Map<string,number>()
  let organized=false
  for(const q of related){if(q.cause_category_counts===null)continue;organized=true;for(const c of q.cause_category_counts)merged.set(c.category,(merged.get(c.category)??0)+c.count)}
  return{key,name:w?leaf(w.knowledge_point):leaf(related[0]!.skills.find(s=>s.key===key)?.label??key),section:w?w.knowledge_point.split('｜').slice(0,-1).join(' · ')||'其他':'其他',chapter:w?chapterOf(w.knowledge_point):'其他',
   related,minRate:Math.min(...related.map(q=>q.class_rate??1)),weak:w?w.weak_student_count:null,strong:w?.weak_tier_student_count??null,evidence:w?w.evidence_student_count:null,
   causes:organized?[...merged].map(([category,count])=>({category,count})).filter(c=>c.count).sort((a,b)=>b.count-a.count).slice(0,2):null,reasonCounts:reasonCounts(related),
   outOfVolume:related.some(q=>q.skills.find(s=>s.key===key)?.in_volume===false)}
 })
})
const inSkills=computed(()=>skillItems.value.filter(i=>!i.outOfVolume))
// Only the original ranges and draft constraints affect these counts.
const metricScope = computed(() => JSON.stringify([
  selectedClasses.value, assistant.filters.curriculum_volume_id, assistant.filters.session_ids,
  assistant.filters.chapter_id, assistant.filters.teaching_progress_chapter_id,
  assistant.scoreRange, assistant.publication, assistant.examState, assistant.publicationPending,
  rules.value.purpose, rules.value.recent_activity_count, rules.value.max_written_questions === 0,
  draftCeiling.value, metricRetry.value,
]))
watch([metricScope, () => assistant.examResult], async (_, __, onCleanup) => {
  targetMetrics.value = {}
  metricState.value = 'idle'
  if (assistant.examState !== 'ready' || !selectedClasses.value.length
    || !inSkills.value.length) return
  const view = assistant.examResult
  // The refresh banner identifies the last publication. Keep its counts
  // visible alongside its exam rows until both are replaced together.
  if (view && !assistant.filters.session_ids?.length && assistant.scoreRange[0] === 0 && assistant.scoreRange[1] === 70) {
    const prepared = view.default_target_metrics
    if (prepared && semesterScope.value && draftCeiling.value === 5 && rules.value.purpose === 'handout'
      && rules.value.recent_activity_count === 3 && rules.value.max_written_questions > 0) {
      targetMetrics.value = prepared
      metricState.value = 'ready'
      return
    }
    // The exam losses don't depend on candidate difficulty, purpose or exclusions.
    if (prepared) {
      targetMetrics.value = Object.fromEntries(Object.entries(prepared).map(([key, counts]) => [key, {
        attempted_loss_student_count: counts.attempted_loss_student_count,
        avoidable_loss_count: counts.avoidable_loss_count,
      }]))
    } else if (view.default_loss_counts) targetMetrics.value = view.default_loss_counts
  }
  if (assistant.publicationPending) return
  metricState.value = 'loading'
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await fetchAssemblyQuickDraft({
      ...assistant.filters, target_keys: null, source_exam_item: null, publication: assistant.publication,
      roster_class_ids: [...classes.value],
      score_rate_range: [...assistant.scoreRange], sort: assistant.sort, question_ids: [], rules: { ...rules.value },
      mode: assistant.draftMode, use_global_limit: assistant.useGlobalLimit, coverage_only: true,
    }, controller.signal)
    if (controller.signal.aborted) return
    if (!result.target_metrics) throw new Error('Missing coverage counts')
    targetMetrics.value = result.target_metrics
    metricState.value = 'ready'
  } catch (error) {
    if (controller.signal.aborted) return
    metricState.value = 'error'
    if (error instanceof ApiError && error.code === 'assembly_publication_changed') void assistant.loadExams()
  }
}, { immediate: true })
const outSkills=computed(()=>skillItems.value.filter(i=>i.outOfVolume))
const skillKeys = computed(() => new Set(skillItems.value.map(item => item.key)))
const extraSkillAll=computed<SkillItem[]>(()=>weaknesses.value.filter(w=>isTargetKey(w.knowledge_key)&&w.weak_student_count>0&&!skillKeys.value.has(w.knowledge_key)).map(w=>({key:w.knowledge_key,name:leaf(w.knowledge_point),section:w.knowledge_point.split('｜').slice(0,-1).join(' · ')||'其他',chapter:chapterOf(w.knowledge_point),related:[],minRate:null,weak:w.weak_student_count,strong:w.weak_tier_student_count??null,evidence:w.evidence_student_count,causes:null,reasonCounts:[],extra:true})))
const chapterOptions = computed(() => {
  const normalizeLabel = (label: string) => label.replace(/\s+/g, '')
  const chapterOrder = new Map(curriculum.selectedVolume?.chapters.map(chapter => [normalizeLabel(chapter.label), chapter.order]))
  const options = new Set([...inSkills.value, ...extraSkillAll.value].map(item => item.chapter))
  const unlistedOrder = Number.MAX_SAFE_INTEGER
  return [...options].sort((left, right) =>
    (chapterOrder.get(normalizeLabel(left)) ?? unlistedOrder) - (chapterOrder.get(normalizeLabel(right)) ?? unlistedOrder)
    || left.localeCompare(right, 'zh-CN', { numeric: true }),
  )
})
// 章节 chips 只看卷内目标与「其他需关注」；未挂/往届组不受章节筛选影响
const chapterHit=(i:SkillItem)=>!needChapters.value.length||needChapters.value.includes(i.chapter)
const uncoveredHit=(i:SkillItem)=>!uncoveredOnly.value||!coveredCounts.value.has(i.key)||i.key===selectedId.value
function calculatePriority(item: SkillItem) {
  const w = weaknessMap.value.get(item.key)
  const focus = w?.priority_weak == null || w.priority_unsteady == null ? undefined
    : { weak: w.priority_weak, unsteady: w.priority_unsteady }
  const base = discussionPriority(focus, item.evidence ?? 0, w?.reference_difficulty ?? 4, w?.mean_mastery ?? w?.mastery ?? null,
    w?.exam_session_count ?? new Set(item.related.map(q => q.session_id)).size)
  return peerPriority(base, targetMetrics.value[item.key], assistant.examResult?.student_count ?? 0)
}
const priorities = computed(() => new Map([...skillItems.value, ...extraSkillAll.value]
  .map(item => [item.key, calculatePriority(item)])))
const priorityScore = (item: SkillItem) => priorities.value.get(item.key) ?? 0
const targetSort=(a:SkillItem,b:SkillItem)=>assistant.sort==='priority'
 ?priorityScore(b)-priorityScore(a)||(b.evidence??0)-(a.evidence??0)||a.key.localeCompare(b.key)
 :assistant.sort==='rate'
 ?(a.minRate??1)-(b.minRate??1)||byNumber(a.key,b.key)
 :(b.strong??0)-(a.strong??0)||(b.weak??0)-(a.weak??0)||attemptedLosses(b.related[0])-attemptedLosses(a.related[0])||byNumber(a.key,b.key)
const visibleInSkills=computed(()=>inSkills.value.filter(i=>chapterHit(i)&&uncoveredHit(i)).sort(targetSort))
const extraSkills=computed(()=>extraSkillAll.value.filter(i=>chapterHit(i)&&uncoveredHit(i)).sort(targetSort))
const needFilterCount = computed(() => [
  needChapters.value.length > 0, uncoveredOnly.value,
  assistant.scoreRange[0] !== 0 || assistant.scoreRange[1] !== 70,
].filter(Boolean).length)
const hasNeedFilters = computed(() => needFilterCount.value > 0)
function resetNeeds() {
  needChapters.value = []
  uncoveredOnly.value = false
  if (assistant.scoreRange[0] !== 0 || assistant.scoreRange[1] !== 70) assistant.scoreRange = [0, 70]
}
const noSkillQuestions=computed(()=>failingQs.value.filter(q=>!q.skill_keys.length).sort(compareOriginals))
const examNeedSections=computed<NeedSection[]>(()=>{
 const sections:NeedSection[]=[{key:'main',label:'',items:visibleInSkills.value.map(item=>({kind:'skill' as const,item})),fold:null}]
 if(noSkillQuestions.value.length)sections.push({key:'noskill',label:`未挂${targetLabel.value}的题（${noSkillQuestions.value.length}）`,items:noskillOpen.value?noSkillQuestions.value.map(q=>({kind:'question' as const,q})):[],fold:'noskill'})
 if(outSkills.value.length)sections.push({key:'out',label:`往届${targetLabel.value}（${outSkills.value.length}）`,items:outOpen.value?outSkills.value.map(item=>({kind:'skill' as const,item})):[],fold:'out'})
 return sections.filter(s=>s.items.length||s.fold)
})
const extraNeedSections = computed<NeedSection[]>(() => [
  { key: 'extra', label: '', items: extraSkills.value.map(item => ({ kind: 'skill', item })), fold: null },
])
const needSections = computed(() => needGroup.value === 'extra' ? extraNeedSections.value : examNeedSections.value)
const needFlat=computed(()=>needSections.value.flatMap(s=>s.items))
type NeedRow = NeedItem | { kind: 'fold'; fold: NeedFold; label: string; open: boolean }
const needRows = computed(() => needSections.value.flatMap((section): NeedRow[] => {
  if (!section.fold) return section.items
  const open = section.fold === 'noskill' ? noskillOpen.value : outOpen.value
  return [{ kind: 'fold', fold: section.fold, label: section.label, open }, ...section.items]
}))
function rowKey(row: NeedRow) {
  return row.kind === 'fold' ? 'fold:' + row.fold : itemId(row)
}

// Match selectItem's default original exactly, including the no-original group.
const pageTargets = computed(() => needFlat.value.flatMap((row): AssemblySelection[] => {
  if (row.kind !== 'skill' || row.item.outOfVolume) return []
  const first = row.item.related[0]
  return [{ target_keys: [row.item.key], source_exam_item: first
    ? { session_id: first.session_id, question_id: first.question_id } : null }]
}))
function visibleTargets() {
  const list = leftList.value
  if (!list) return []
  const { left, top } = list.getBoundingClientRect()
  const first = document.elementFromPoint?.(left + 12, top + 8)?.closest<HTMLElement>('[data-target]')
  const hovered = list.querySelector<HTMLElement>('[data-target]:hover')
  return [hovered?.dataset.target, first?.dataset.target]
}

watch([() => assistant.prefetchScope, () => assistant.examResult, () => assistant.publicationPending,
  () => props.active, () => JSON.stringify(pageTargets.value)], (_, __, cleanup) => {
  if (props.active === false || !assistant.examResult || assistant.publicationPending || relative.value
    || !pageTargets.value.length) return
  const request = new AbortController()
  let timer: ReturnType<typeof setTimeout>
  let running = false
  let done = false
  const available = () => assistant.state === 'ready' && assistant.examState === 'ready' && !assistant.waiting && !assistant.isStale
    && !assistant.readingBasis && !document.hidden
  function schedule(delay: number) {
    clearTimeout(timer)
    if (!done && !running && !request.signal.aborted && available()) timer = setTimeout(readNext, delay)
  }
  async function readNext() {
    if (!available()) return
    const targets = pageTargets.value
    const index = (key?: string) => targets.findIndex(target => target.target_keys?.[0] === key)
    const selected = index(assistant.selectedKey)
    const [pointed, first] = visibleTargets()
    const start = Math.max(0, index(first))
    const priority = [index(pointed), start, selected + 1, selected - 1]
    const order = new Set([...priority.map(i => targets[i]), ...targets.slice(start), ...targets.slice(0, start)])
    running = true
    // One small request at a time. Leave room in the cache for manual selections.
    done = !await assistant.prefetchPages([...order].filter((t): t is AssemblySelection => !!t).slice(0, 48), request.signal)
    running = false
    schedule(50)
  }
  // Give explicit selections the first turn after opening or changing filters.
  const resume = () => schedule(750)
  const stop = watch(available, resume, { immediate: true })
  document.addEventListener('visibilitychange', resume)
  cleanup(() => {
    request.abort()
    stop()
    clearTimeout(timer)
    document.removeEventListener('visibilitychange', resume)
  })
}, { immediate: true })

function resetNeedScroll() {
  if (leftList.value) leftList.value.scrollTop = 0
}

function revealNeedItem(id: string, group: NeedGroup) {
  const sections = group === 'extra' ? extraNeedSections.value : examNeedSections.value
  if (!sections.some(section => section.items.some(item => itemId(item) === id))) return
  needGroup.value = group
  void nextTick(scrollToSelected)
}

function scrollToSelected() {
  leftList.value?.querySelector('.ca-need.is-selected')?.scrollIntoView?.({ block: 'nearest' })
}

function toggleFold(fold: NeedFold) {
  const expanded = fold === 'noskill' ? noskillOpen : outOpen
  expanded.value = !expanded.value
}

watch(needGroup, resetNeedScroll)
watch([needChapters, uncoveredOnly, () => assistant.scoreRange, () => assistant.sort], async () => {
  resetNeedScroll()
  await nextTick()
  scrollToSelected()
}, { deep: true })

const selectableOriginals = computed(() => replacingId.value ? examQs.value : failingQs.value)
const selectedNoSkill=computed(()=>selectableOriginals.value.find(q=>q.key===selectedNoSkillKey.value)??null)
const currentOriginal=computed(()=>selectableOriginals.value.find(q=>q.key===activeOriginalKey.value)??null)
const originalLabel = computed(() => currentOriginal.value
  ? `${examShortTitle(currentOriginal.value.session_id)} · ${questionLabel(currentOriginal.value.question_id)}`
  : '')
const originalBlocks = computed(() => original.value?.rich_content?.question_blocks)
const originalStem = computed(() => original.value?.question_text || currentOriginal.value?.question_text || '')
const originalText = computed(() => originalStem.value.replace(/\[\[IMAGE:[^\]]*\]\]/g, '').replace(/<u>\s*<\/u>/gi, '____').trim())
const originalMissingImages = computed(() => !originalBlocks.value?.length && originalStem.value.includes('[[IMAGE:'))
const originalReasonCounts=computed(()=>reasonCounts(currentOriginal.value?[currentOriginal.value]:[]))
const originalCauseMessage = computed(() => currentOriginal.value ? causeAvailabilityMessage(currentOriginal.value) : '')
const recentDoneNote=computed(()=>rules.value.recent_activity_count>0&&Boolean(currentOriginal.value?.bank_question_id))
const activeItem=computed<SkillItem|null>(()=>{
 if(selectedNoSkill.value)return null
 const key=selectedOutSkillKey.value||assistant.selectedKey
 if(!key)return null
 const found=skillItems.value.find(i=>i.key===key)??extraSkillAll.value.find(i=>i.key===key)
 if(found)return found
 const w=weaknessMap.value.get(key),q=selectableOriginals.value.find(q=>q.skill_keys.includes(key))
 if(!w&&!q)return null
 return{key,name:w?leaf(w.knowledge_point):leaf(q!.skills.find(s=>s.key===key)?.label??key),section:w?w.knowledge_point.split('｜').slice(0,-1).join(' · ')||'其他':'其他',chapter:w?chapterOf(w.knowledge_point):'其他',related:q?[q]:[],minRate:q?.class_rate??null,weak:w?w.weak_student_count:null,strong:w?.weak_tier_student_count??null,evidence:w?w.evidence_student_count:null,causes:q?.cause_category_counts?[...q.cause_category_counts].filter(c=>c.count).sort((a,b)=>b.count-a.count).slice(0,2):null,reasonCounts:reasonCounts(q?[q]:[]),
  outOfVolume:q?.skills.find(s=>s.key===key)?.in_volume===false||undefined}
})
const originalOtherSkills = computed(() => currentOriginal.value?.skills.filter(skill => skill.key !== activeItem.value?.key) ?? [])
const activeOutOfVolume=computed(()=>activeItem.value?.outOfVolume===true)
const showCandidates = computed(() => !selectedNoSkill.value && !activeOutOfVolume.value)
const originalOnlyReason = computed(() => {
  if (showCandidates.value) return ''
  const reason = selectedNoSkill.value ? `这道题未挂${targetLabel.value}` : `这个${targetLabel.value}不属于本册`
  if (!currentOriginal.value?.bank_question_id) return `${reason}，原题也未关联题库。`
  return recentDoneNote.value ? `${reason}，不能匹配新题。` : `${reason}，只能加入原题。`
})
const noMatchingNeed = computed(() => assistant.examState === 'ready' && !assistant.publicationPending
  && !needFlat.value.length && !replacingId.value && (needGroup.value === 'extra' || hasNeedFilters.value || !!examNeedSections.value.length))
const remainingOriginals = computed(() => activeItem.value?.related.slice(3) ?? [])
const selectedInMore = computed(() => remainingOriginals.value.some(q => q.key === activeOriginalKey.value))
function closeQuestionPopover() {
  if (activePopover.value === 'more' || activePopover.value.startsWith('tiers-')) activePopover.value = ''
}
let similarGeneration = 0
function clearSimilar() {
  similarGeneration++
  similar.value.clear()
  similarPending.value.clear()
  similarErrors.value.clear()
}
watch([relative, () => assistant.result], clearSimilar)
watch([selectedId, () => currentOriginal.value?.key],()=>{
 originalOpen.value = false
 closeQuestionPopover()
 clearSimilar()
 if(matchingBody.value?.scrollTop)matchingBody.value.scrollTop=0
})
function itemId(item:NeedItem){return item.kind==='skill'?item.item.key:item.q.key}
async function selectItem(item: NeedItem, original = item.kind === 'skill' ? item.item.related[0] : undefined) {
  relative.value = ''
  replacingId.value = null
  closeQuestionPopover()
  if (item.kind === 'question') {
    noskillOpen.value = true
    selectedNoSkillKey.value = item.q.key
    selectedOutSkillKey.value = ''
    activeOriginalKey.value = item.q.key
    revealNeedItem(item.q.key, 'exam')
    return
  }
  const target = item.item
  selectedNoSkillKey.value = ''
  activeOriginalKey.value = original?.key ?? ''
  if (target.outOfVolume) {
    outOpen.value = true
    selectedOutSkillKey.value = target.key
    revealNeedItem(target.key, 'exam')
    return
  }
  selectedOutSkillKey.value = ''
  const request = assistant.selectSkill(target.key, original)
  revealNeedItem(target.key, target.extra ? 'extra' : 'exam')
  await request
}
function selectRelated(question?: AssemblyExamQuestion) {
  const key = question?.key ?? ''
  if (activeOriginalKey.value === key) return
  activeOriginalKey.value = key
  relative.value = ''
  replacingId.value = null
  if (activeItem.value && showCandidates.value) void assistant.selectSkill(activeItem.value.key, question)
}
function questionLabel(id:string){return id.replace(/^Q/,'').replace(/\(P(\d+)\)/g,'($1)')}
function examShortTitle(id:number){return examTitle(id).replace(/学情反馈$/,'')}
function targetTitle(item:SkillItem){return `${item.name}\n${item.section} · ${item.evidence===null?'—':item.evidence} 人有证据`}
function targetPill(item: SkillItem) {
  if (assistant.sort === 'priority') return { text: item.evidence ? '优先值 ' + priorityScore(item).toFixed(2) : '依据不足', cls: 'is-num' }
  if (assistant.sort === 'rate') return {
    text: item.minRate == null ? '—' : percent(item.minRate),
    cls: item.minRate == null ? '' : item.minRate < .6 ? 'is-red' : 'is-amber',
  }
  return { text: '薄弱 ' + (item.strong ?? '—') + ' 人', cls: 'is-num' }
}
const title=computed(()=>assembly.draft.title&&!assembly.draft.assembly_context?.title_generated?assembly.draft.title:(curriculum.selectedVolume?.grade??'')+selectedClasses.value.map(n=>n.replace(/班$/,'')).join('、')+'班 '+(selectedClasses.value.length===1?(exams.value[0]?.title.match(/第[一二三四五六七八九十\d]+周/)?.[0]??''):'')+'补偿练习')
const questionMap=computed(()=>new Map([...assistant.questions,...promotedQuestions.value].map(q=>[q.id,q])))
const sourceMatch = computed(() => {
  const source = assistant.result?.source_match
  const question = currentOriginal.value
  return source && question && source.session_id === question.session_id && source.question_id === question.question_id ? source : null
})
const originalDifficulty = computed(() => sourceMatch.value?.difficulty ?? null)
function difficultyRelation(d:number|null|undefined){const b=originalDifficulty.value;return !b||d==null?'':d<b-.8?'更基础':d>b+.8?'更难':'相当'}
const candidatePool=computed(()=>{
 const result=assistant.result
 if(!result||(assistant.selectedKey&&!result.selected_target_keys.includes(assistant.selectedKey)))return []
 if ((currentOriginal.value || result.source_match) && !sourceMatch.value) return []
 return result.candidates
})
const visibleGroups = computed(() => candidatePool.value.slice(0, assistant.visibleCount))
const groupDetails = computed(() => new Map([
  ...candidatePool.value, ...(assistant.result?.variants ?? []),
].map(item => [item.question_id, item])))
const hasMore = computed(() => assistant.hasMore)
const busy = computed(() => assistant.state === 'loading' || assistant.waiting || assistant.isStale || assistant.examState === 'loading')
const candidateCountReady = computed(() =>
  assistant.examState === 'ready' && assistant.state === 'ready' && assistant.result !== null
  && !busy.value && !assistant.publicationPending && !assistant.readingBasis,
)
const candidateEmptyTitle = computed(() => {
  if (relative.value) return `「${relativeLabels[relative.value]}」范围内暂无候选题，可查看全部。`
  if (sourceMatch.value?.kind === 'question') return '当前条件下没有合适的同目标题，可调整筛选或出卷设置。'
  if (sourceMatch.value?.fallback_reason === 'no_matching_candidate') return `本问暂无直接匹配，当前条件下也没有合适的同${targetLabel.value}参考。`
  return '当前条件下没有直接考查这个目标的合适题目。可调整题型、出卷设置或所选目标。'
})
const canAct=computed(()=>!busy.value&&assistant.state!=='error'&&assistant.examState!=='error'&&rosterReady.value&&assembly.loadState!=='loading'&&assembly.loadState!=='error'&&!quickBusy.value)
const canQuickDraft=computed(()=>canAct.value&&!assistant.publicationPending&&!assistant.readingBasis
 && !replacingId.value && visibleInSkills.value.length>0&&assembly.selectedQuestionCount<rules.value.question_count)
const quickDraftHint = computed(() => {
  if (assistant.publicationPending) return '请先更新考试依据'
  if (replacingId.value) return '请先完成或取消换题'
  if (!failingQs.value.length) return '当前得分率区间内没有失分题'
  if (assembly.selectedQuestionCount >= rules.value.question_count) return '已达到班级组卷题数，可在班级出卷设置中调整'
  if (!visibleInSkills.value.length) return '当前章节没有可配题的失分目标'
  return `按所选章节和得分率范围起草，新增题不超过 ${draftCeiling.value} 级，已有题目保留`
})
function clearCandidateFilters() {
  relative.value = ''
  assistant.filters.question_type = ''
  for (const [key] of quickFilters) assistant.filters[key] = false
}
// 入篮只更新覆盖数量，不需要重新归类、排序全部考试题。
const sourceCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const id of assembly.draft.order_ids) {
    const key = sources.value[id]?.key
    if (key) counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return counts
})
function coverage(q:AssemblyExamQuestion){
 const n=sourceCounts.value.get(q.key)
 if(n)return '已配 '+n+' 题'
 const shared=q.skill_keys.find(k=>coveredCounts.value.has(k))
 if(!shared)return ''
 const other=failingQs.value.find(v=>v.key!==q.key&&v.skill_keys.includes(shared)&&sourceCounts.value.has(v.key))
 return other?`与 ${other.question_id} 同${targetLabel.value}，一起覆盖`:`同${targetLabel.value}已配题，一起覆盖`
}
const coveredCount = computed(() => failingQs.value.filter(q =>
  sourceCounts.value.has(q.key) || q.skill_keys.some(key => coveredCounts.value.has(key))).length)
function percent(v:number|null){return v===null?'暂无成绩':Math.round(v*100)+'%'}
function examTitle(id:number){return exams.value.find(e=>e.session_id===id)?.title??'考试'}
// 知识点路径首段是分册名（如“八年级上册”），章取“第…章”那一段。
function chapterOf(point:string){const parts=point.split('｜').map(p=>p.trim()).filter(Boolean);return parts.find(p=>/^第[一二三四五六七八九十百\d]+章/.test(p))??parts[1]??parts[0]??'其他'}
function leaf(s:string){return knowledgeLeafLabel(s).replace(/^(技能|题型)[·：:]\s*/,'')}
function causeTop(q:AssemblyExamQuestion){return [...(q.cause_category_counts??[])].filter(c=>c.count).sort((a,b)=>b.count-a.count).slice(0,2)}
const COLORS=['var(--color-accent)','var(--color-info)','var(--color-warning-mark)','var(--color-chart-soft)','var(--color-text-muted)','var(--color-teacher)','var(--color-danger)']
const causeHint=computed(()=>{const c=currentOriginal.value&&causeTop(currentOriginal.value)[0]?.category;return !c?'':c==='未作答'?'未作答人数较多，可先找一道基础题确认作答起点':c==='计算与化简'?'可优先练这小问的计算步骤':'以「'+c+'」为主，可先练这小问的对应步骤'})
const nzCauses=computed(()=>(currentOriginal.value?.cause_category_counts??[]).map((c,i)=>({category:c.category,count:c.count,color:i})).filter(c=>c.count))
function context():AssemblyContext{return {class_ids:[...selectedClasses.value],session_ids:[...(assistant.filters.session_ids??[])],curriculum_volume_id:assistant.filters.curriculum_volume_id,title_generated:!assembly.draft.title||assembly.draft.assembly_context?.title_generated,target_kind:targetKind.value,sources:{...sources.value}}}
function skillSource() {
  const item = activeItem.value
  const question = currentOriginal.value
  if (!item) return undefined
  return sourceMatch.value?.kind === 'question' && question
    ? { key: question.key, label: originalLabel.value, skill_keys: [item.key] }
    : { key: 'skill:' + item.key, label: item.name, skill_keys: [item.key] }
}
function examSource(q:AssemblyExamQuestion){return{key:q.key,label:examTitle(q.session_id)+'·'+q.question_id,skill_keys:q.skill_keys,original:true}}
async function add(id:number,source=skillSource()){
 if(!canAct.value||assembly.draft.basket_ids.includes(id))return
 const next=context()
 if(source)next.sources[id]=source
 if(replacingId.value)delete next.sources[replacingId.value]
 const ids=assembly.draft.order_ids.filter(q=>q!==replacingId.value)
 const replaced = replacingId.value
 const preview = questionMap.value.get(id) ?? (original.value?.id === id ? original.value : undefined)
   ?? [...similar.value.values()].flat().find(question => question.id === id)
 const ok = await edit(replaced ? '换题' : '加入', () => assembly.saveClassDraft({
   ...assembly.draft, practice_rules: { ...rules.value }, assembly_context: next, title: title.value,
   basket_ids: [...ids, id],
   order_ids: replaced ? assembly.draft.order_ids.map(q => q === replaced ? id : q) : [...ids, id],
   sections: assembly.draft.sections.map(s => ({ ...s, question_ids: s.question_ids.map(q => q === replaced ? id : q) })),
 }, preview))
 if (ok) {
   blocked.value = {}
   if (replacingId.value === replaced) replacingId.value = null
   actionMessage.value = ''
 } else if (assembly.message.includes('同一技能')) blocked.value[id] = assembly.message
}
async function replaceSkill(id:number){const c=candidates.value.find(c=>c.question_id===id);const q=assembly.orderedQuestions.find(q=>questionSkills(q).some(k=>c?.target_keys.includes(k)));if(q){replacingId.value=q.id;await add(id)}}
// 服务端预判：与 PUT /draft 同一套出卷规则，提前置灰而不是保存被 422 弹回
const addability=ref(new Map<number,AssemblyAddabilityVerdict>())
const addabilityBase=computed(()=>assembly.draft.order_ids.filter(id=>id!==replacingId.value))
const addabilityIds=computed(()=>{const ids=new Set<number>(visibleGroups.value.flatMap(c=>[c.question_id,...(c.similar_question_ids??[])]));for(const list of similar.value.values())for(const q of list)ids.add(q.id);const o=currentOriginal.value?.bank_question_id;if(o)ids.add(o);return[...ids]})
const paperFull=computed(()=>addabilityBase.value.length>=rules.value.question_count)
const addabilityBasis=computed(()=>JSON.stringify([addabilityBase.value,rules.value,selectedClasses.value,assistant.filters.session_ids??[],assistant.filters.curriculum_volume_id]))
const addabilityVerdictBasis=ref('')
let addabilitySerial=0,addabilityTimer:ReturnType<typeof setTimeout>|undefined
watch([() => addabilityIds.value.join(','), addabilityBasis, busy],()=>{const n=++addabilitySerial;clearTimeout(addabilityTimer)
 if(busy.value)return
 addabilityTimer=setTimeout(async()=>{const pending=addabilityIds.value.filter(id=>!addabilityBase.value.includes(id))
  if(!pending.length){if(n===addabilitySerial)addability.value=new Map();return}
  try {
   // The addability endpoint accepts at most 200 ids per request, including folded variants.
   const verdicts = new Map<number, AssemblyAddabilityVerdict>()
   for (let i = 0; i < pending.length; i += 200) {
     const r = await fetchAssemblyAddability({
       order_ids: [...addabilityBase.value], candidate_ids: pending.slice(i, i + 200), rules: { ...rules.value },
       class_ids: [...selectedClasses.value], session_ids: [...(assistant.filters.session_ids ?? [])],
       curriculum_volume_id: assistant.filters.curriculum_volume_id,
     }, pageController.signal)
     if (n !== addabilitySerial) return
     for (const item of r.items) verdicts.set(item.question_id, item)
   }
   addability.value = verdicts
   addabilityVerdictBasis.value=addabilityBasis.value
  }catch{if(n===addabilitySerial){addability.value=new Map();addabilityVerdictBasis.value=''}}},150)})
function addabilityOf(id:number){return addabilityVerdictBasis.value===addabilityBasis.value?addability.value.get(id):undefined}
function canJoin(id: number) {
  const verdict = addabilityOf(id)
  return !isInBasket(id) && verdict && !verdict.code
}
const representatives = computed(() => visibleGroups.value.map(head => {
  const ids = head.similar_question_ids ?? []
  const blocked = isInBasket(head.question_id) || Boolean(addabilityOf(head.question_id)?.code)
  const next = blocked ? ids.find(canJoin) : undefined
  return { head, next, available: ids.filter(canJoin).length }
}))
watch([() => assistant.result, () => representatives.value.map(group => group.next).join(',')], async (_, __, cleanup) => {
  const controller = new AbortController()
  cleanup(() => controller.abort())
  promotedQuestions.value = []
  const ids = representatives.value.flatMap(group => group.next && groupDetails.value.has(group.next) ? [group.next] : [])
  if (!ids.length) return
  try {
    const previews = await assistant.previewsFor(ids, controller.signal)
    if (!controller.signal.aborted) promotedQuestions.value = previews
  } catch {
    // The checked alternatives remain accessible through the disclosure.
  }
})
const candidates = computed(() => representatives.value.flatMap(({ head, next, available }) => {
  const alternative = next && questionMap.value.has(next) ? groupDetails.value.get(next) : undefined
  const item = alternative ?? head
  const question = questionMap.value.get(item.question_id)
  if (!question) return []
  const ids = alternative ? [head.question_id, ...(head.similar_question_ids ?? []).filter(id => id !== next)]
    : head.similar_question_ids
  const hint = alternative ? '原代表题已入篮或受限，已显示可加入的变式题' : next ? '组内仍有 ' + available + ' 道变式可加入' : ''
  return [{ ...item, question, similar_question_ids: ids, hint }]
}))
watch(() => candidates.value.map(c => c.question_id).join(','), clearSimilar)
const basketCoverage = shallowRef<AssemblyQuickResult['basket_coverage']>()
const coverageRetry = ref(0)
const coverageFailed = ref(false)
const previewChanges = computed(() => Object.fromEntries(candidates.value.flatMap(({ question_id: id }) => {
  const verdict = addabilityOf(id)
  if (isInBasket(id) || (verdict?.code && !verdict.replace_question_id)) return []
  return [[id, verdict?.replace_question_id ?? replacingId.value ?? null] as const]
})))
// Reuse one read-only matching pass for the whole visible list. A late response
// must never describe a different basket, class selection or replacement.
watch([metricScope, addabilityBasis, () => JSON.stringify(previewChanges.value), busy,
  () => assistant.examResult, () => props.active, showCandidates, coverageRetry], (_, __, onCleanup) => {
  basketCoverage.value = undefined
  coverageFailed.value = false
  if (props.active === false || busy.value || !showCandidates.value || assistant.examState !== 'ready'
    || assistant.publicationPending || !selectedClasses.value.length || !inSkills.value.length) return
  const controller = new AbortController()
  const timer = setTimeout(async () => {
    try {
      const result = await fetchAssemblyQuickDraft({
        ...assistant.filters, target_keys: null, source_exam_item: null, publication: assistant.publication,
        roster_class_ids: [...classes.value], score_rate_range: [...assistant.scoreRange], sort: assistant.sort,
        question_ids: [...assembly.draft.order_ids], rules: { ...rules.value },
        coverage_only: true, use_global_limit: true, preview_changes: previewChanges.value,
      }, controller.signal)
      if (controller.signal.aborted) return
      basketCoverage.value = result.basket_coverage
    } catch {
      if (!controller.signal.aborted) coverageFailed.value = true
    }
  }, 250)
  onCleanup(() => { clearTimeout(timer); controller.abort() })
}, { immediate: true })
function addabilityStale(id:number){return addabilityVerdictBasis.value!==addabilityBasis.value&&addability.value.has(id)}
function addShortLabel(v:AssemblyAddabilityVerdict){return {count:`已满 ${addabilityBase.value.length}/${rules.value.question_count}`,written:'解答题已满',skill:`同${targetLabel.value}已满`,similar:'与已选题相似',task:'与已选题重复',difficulty:'难度超限',recent:'近期原题',unavailable:'缺训练资料',paper:'试卷需先处理'}[v.code??'']??v.message??'不可加入'}
function isInBasket(id: number) {
  return assembly.draft.basket_ids.includes(id)
}
function isCheckingAdd(id: number) {
  return !isInBasket(id) && addabilityStale(id)
}
function basketTitle(id: number) {
  if (isInBasket(id)) return ''
  return isCheckingAdd(id) ? '正在检查入篮条件' : addabilityOf(id)?.message ?? ''
}
function toggleCandidate(id: number) {
  return isInBasket(id) ? edit('移出', () => assembly.removeQuestion(id)) : add(id)
}
async function toggleSimilarQuestions(questionId: number, similarIds: number[]): Promise<void> {
  if (similar.value.has(questionId) || similarErrors.value.has(questionId)) {
    similar.value.delete(questionId)
    similarErrors.value.delete(questionId)
    return
  }
  await loadSimilar(questionId, similarIds)
}
async function loadSimilar(questionId: number, similarIds: number[]) {
  const generation = similarGeneration
  if (similarPending.value.has(questionId)) return
  similarErrors.value.delete(questionId)
  similarPending.value.add(questionId)
  try {
    const questions = await assistant.previewsFor(similarIds, pageController.signal)
    if (generation === similarGeneration) similar.value.set(questionId, questions)
  } catch {
    if (generation === similarGeneration) similarErrors.value.add(questionId)
  } finally {
    if (generation === similarGeneration) similarPending.value.delete(questionId)
  }
}
async function addByReplacing(candidateId:number,replaceId:number,source?:ReturnType<typeof skillSource>|ReturnType<typeof examSource>){replacingId.value=replaceId;await add(candidateId,source)}
const activeRatio = computed(() => {
  const item = activeItem.value
  return item && item.strong != null && item.weak != null ? needRatio(item) : null
})
function needRatio(item:SkillItem){const evidence=item.evidence??0
 if(evidence<=0)return null
 const weak=Math.max(item.weak??0,0),den=Math.max(evidence,weak),strong=Math.min(Math.max(item.strong??0,0),weak)
 return{strong,unsteady:weak-strong,evidence,red:strong/den*100,amber:(weak-strong)/den*100,title:`明显薄弱 ${strong} 人 · 还不稳 ${weak-strong} 人 · 有证据 ${evidence} 人`}}
function changeClasses(ids:string[]){
 if(!ids.length)return
 assistant.selectClasses(ids)
 scopeMessage.value=assembly.selectedQuestionCount?'试卷保留，覆盖情况按所选班级显示':''
}
function toggleClass(n:string){changeClasses(selectedClasses.value.includes(n)?selectedClasses.value.filter(v=>v!==n):[...selectedClasses.value,n])}
function selectAllClasses(checked:boolean){changeClasses(checked?classes.value:selectedClasses.value.slice(0,1))}
watch(() => assistant.filters.curriculum_volume_id, () => { needChapters.value = [] })
watch(() => assembly.draft, draft => {
  if (replacingId.value && !draft.order_ids.includes(replacingId.value)) replacingId.value = null
  if (!quickBusy.value) actionMessage.value = ''
  if (!draft.order_ids.length) scopeMessage.value = ''
  blocked.value = {}
})
watch([selectedClasses,()=>assistant.filters.curriculum_volume_id],()=>{
 actionMessage.value = ''
 actionError.value = false
 blocked.value = {}
 selectedNoSkillKey.value='';selectedOutSkillKey.value='';activeOriginalKey.value=''
 replacingId.value=null;relative.value=''
 needGroup.value='exam';resetNeedScroll()
})
watch([rosterReady,()=>assistant.examState,()=>assistant.examResult],([roster,state,evidence])=>{
 if(!roster||state!=='ready'||!evidence||noClassEvidence.value)return
 const first=needFlat.value[0]
 const stillSelected=selectedNoSkillKey.value?selectedNoSkill.value:activeItem.value
 if(first&&!stillSelected){void selectItem(first);return}
 const item=activeItem.value
 if(item&&!replacingId.value&&!item.related.some(q=>q.key===activeOriginalKey.value))selectRelated(item.related[0])
 if(!selectedNoSkill.value&&!activeOutOfVolume.value&&assistant.canSearch&&!assistant.waiting
  &&(!assistant.result||assistant.isStale))void assistant.search(true)
})
watch([needFlat,()=>assistant.result,()=>assistant.state,replacingId],()=>{
 if(assistant.examState!=='ready'||replacingId.value)return
 const selected = needFlat.value.find(item => itemId(item) === selectedId.value)
 if (selected?.kind === 'skill' && !selected.item.related.some(q => q.key === activeOriginalKey.value)) {
  selectRelated(selected.item.related[0])
 }
 const first=needFlat.value[0]
 if(!selected&&first&&assistant.result&&assistant.state!=='loading')void selectItem(first)
 if(!first&&!currentOriginal.value)selectRelated()
})
watch([
  () => rules.value.recent_activity_count,
  () => rules.value.difficulty_max,
  () => rules.value.purpose,
], ([recent_activity_count, difficulty_max, purpose]) => {
  Object.assign(assistant.filters, { recent_activity_count, difficulty_max, purpose })
  assistant.scheduleSearch()
}, { immediate: true })
watch(() => [assistant.filters.question_type, relative.value, ...quickFilters.map(([key]) => assistant.filters[key])],
  () => assistant.scheduleSearch(), { flush: 'sync' })
watch([() => originalOpen.value ? currentOriginal.value?.bank_question_id : null, () => assistant.publication, originalReload], async ([id], _previous, onCleanup) => {
  original.value = null
  originalLoadState.value = id ? 'loading' : 'ready'
  if (!id) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const items = await assistant.previewsFor([id], controller.signal)
    if (controller.signal.aborted) return
    original.value = items[0] ?? null
    originalLoadState.value = 'ready'
  } catch {
    if (!controller.signal.aborted) originalLoadState.value = 'error'
  }
}, { immediate: true })
let appliedSkill=''
watch(() => assistant.result, result => {
  const key = props.initialSkill
  if (!key || !result || appliedSkill === key) return
  appliedSkill = key
  const item = skillItems.value.find(target => target.key === key) ?? extraSkillAll.value.find(target => target.key === key)
  if (item) void selectItem({ kind: 'skill', item })
  else if (result.weaknesses.some(target => target.knowledge_key === key)) void assistant.selectSkill(key)
  else actionMessage.value = `${targetLabel.value}不在当前班级与章节结果中，当前选择已保留。`
})
void loadRoster()
watch([rosterReady,()=>curriculum.selectedVolumeId],([ready,id])=>{
 assistant.setVolume(id??'')
 if(ready)void assistant.loadExams()
},{immediate:true})
async function quickDraft(){
 if(!canQuickDraft.value)return
 actionError.value=false
 quickBusy.value=true;actionMessage.value='正在计算整卷去重覆盖…'
 const signal=pageController.signal, evidence=assistant.examResult
 const orderedKeys = () => visibleInSkills.value.map(item => item.key)
 const scope=()=>JSON.stringify([assistant.filters,rules.value,assistant.scoreRange,assistant.sort,needChapters.value,
   assistant.draftMode,assistant.useGlobalLimit,orderedKeys().sort()])
 const basis=scope()
 const isCurrent=()=>!signal.aborted&&assistant.examState==='ready'&&!assistant.publicationPending&&!assistant.readingBasis
  &&assistant.examResult===evidence&&scope()===basis
 try{
  if (!await assembly.whenSaved()) {
    actionMessage.value = ''
    return
  }
  if(!isCurrent()){if(!signal.aborted)actionMessage.value='试卷或依据已变化，请重新起草；原草稿保留。';return}
  const revision=assembly.draft.revision
  const existing=assembly.draft.order_ids.length
  const r=await fetchAssemblyQuickDraft({...assistant.filters,source_exam_item:null,publication:assistant.publication,
   mode:assistant.draftMode,use_global_limit:assistant.useGlobalLimit,
   question_ids:[...assembly.draft.order_ids],rules:{...rules.value},score_rate_range:[...assistant.scoreRange],sort:assistant.sort,ordered_target_keys:orderedKeys()},signal)
  if(!isCurrent()||assembly.draft.revision!==revision){if(!signal.aborted)actionMessage.value='试卷或依据已变化，请重新起草；原草稿保留。';return}
  const next=context()
  for(const a of r.additions)next.sources[a.question_id]={key:a.source.key,label:examTitle(a.source.session_id)+'·'+a.source.question_id,skill_keys:a.source.skill_keys}
  const ids=[...assembly.draft.order_ids,...r.question_ids]
  const ok=!r.question_ids.length||await edit('起草', () => assembly.saveClassDraft({...assembly.draft,practice_rules:{...rules.value},assembly_context:next,title:title.value,basket_ids:ids,order_ids:ids}))
  const labels:Record<string,string>={skill:`同${targetLabel.value}已配`,written:'解答题已满',difficulty:'难度超限',similar:'相似',unavailable:'无可配题'}
  const skipped = Object.entries(r.skipped).filter(([,n])=>n>0).map(([k,n])=>(labels[k] ?? '其他原因')+' '+n).join('、')
  const summary = r.question_ids.length ? `已起草 ${r.question_ids.length} 题，试卷共 ${ids.length} / ${rules.value.question_count} 题。` : '没有可补充的题目，试卷未变。'
  actionMessage.value = ok && await assembly.whenSaved() ? summary + draftSummary(r, existing) + skipped : ''
 }catch(error){
  actionError.value = true
  if(!signal.aborted){
   if(error instanceof ApiError&&error.code==='assembly_publication_changed'){
    actionMessage.value='考试依据已更新，请重新起草。'
    void assistant.loadExams()
   }else if(error instanceof ApiError&&error.code==='assembly_source_changed'){
    void assistant.loadExams()
    actionMessage.value='题库在起草期间已更新，已有题目保留，请重新起草。'
   }else actionMessage.value='起草暂时失败，原试卷保留，请重试。'
  }
 }finally{quickBusy.value=false}
}
async function proceed() {
  actionMessage.value = ''
  if (await assembly.whenSaved()) emit('edit')
}
function switchSource(id:number){const source=sources.value[id]
 if(!source){actionMessage.value=`来源不在本学期依据中，请核对教学学期或${targetLabel.value}。`;return}
 if(source.key.startsWith('skill:')){const key=source.key.slice(6),out=outSkills.value.find(i=>i.key===key);selectedNoSkillKey.value='';replacingId.value=null
  if(out){outOpen.value=true;selectedOutSkillKey.value=key;activeOriginalKey.value=out.related[0]?.key??'';revealNeedItem(key,'exam');return}
  selectedOutSkillKey.value='';activeOriginalKey.value='';void assistant.selectSkill(key)
  revealNeedItem(key,extraSkillAll.value.some(item=>item.key===key)?'extra':'exam');replacingId.value=id;return}
 const q=examQs.value.find(q=>q.key===source.key)
 if(!q){actionMessage.value=`来源不在本学期依据中，请核对教学学期或${targetLabel.value}。`;return}
 const key=source.skill_keys.find(key=>q.skill_keys.includes(key))??q.skill_keys[0]
 if(!key){void selectItem({kind:'question',q});replacingId.value=id;return}
 const item=skillItems.value.find(i=>i.key===key)??extraSkillAll.value.find(i=>i.key===key)
 if(item){void selectItem({kind:'skill',item},q);replacingId.value=id}
 else{selectedNoSkillKey.value='';activeOriginalKey.value=q.key;replacingId.value=null
  if(q.skills.find(s=>s.key===key)?.in_volume===false){selectedOutSkillKey.value=key;return}
  selectedOutSkillKey.value='';void assistant.selectSkill(key,q);replacingId.value=id}
}
function focusOriginalClose(event: Event) {
  const closeButton = event.target instanceof HTMLElement
    ? event.target.querySelector<HTMLButtonElement>(':scope > .app-icon-button')
    : null
  if (!closeButton) return
  event.preventDefault()
  closeButton.focus({ preventScroll: true })
}
async function keys(event: KeyboardEvent) {
  const target = event.target instanceof Element ? event.target : null
  if (props.active === false || originalOpen.value || activePopover.value || event.defaultPrevented || event.isComposing) return
  if (event.ctrlKey || event.metaKey || event.altKey || target?.closest('input,select,textarea,[contenteditable],[role="slider"],.app-select')) return
  if (basketOpen.value || target?.closest('[role="dialog"], [role="alertdialog"]')) return
  const key = event.key.toLowerCase()
  if (key === 'escape' && replacingId.value) { replacingId.value = null; return }
  const focusRow = Boolean(target?.closest('.ca-need'))
  if (key !== 'w' && key !== 's' && !(focusRow && ['arrowup', 'arrowdown', 'home', 'end'].includes(key))) return
  event.preventDefault()
  const list = needFlat.value
  const selected = list.findIndex(item => itemId(item) === selectedId.value)
  const direction = key === 'w' || key === 'arrowup' ? -1 : 1
  const index = key === 'home' ? 0 : key === 'end' ? list.length - 1
    : selected >= 0 ? selected + direction : direction > 0 ? 0 : list.length - 1
  const item = list[Math.max(0, Math.min(list.length - 1, index))]
  if (!item || itemId(item) === selectedId.value) return
  void selectItem(item)
  await nextTick()
  const row = leftList.value?.querySelector<HTMLElement>('.ca-need.is-selected')
  if (focusRow) row?.focus({ preventScroll: true })
  row?.scrollIntoView?.({ block: 'nearest' })
}
async function loadRoster() {
 rosterError.value = false
 try{
  const roster = rosterRead.take() ?? await rosterRead.read(pageController.signal)
  if(pageController.signal.aborted)return
  classes.value = roster
  const previous = selectedClasses.value.filter(name => classes.value.includes(name))
  assistant.setRoster(classes.value)
  if (previous.length && previous.length !== classes.value.length) assistant.selectClasses(previous)
  rosterReady.value=true
 }catch{if(!pageController.signal.aborted)rosterError.value = true}
}
watch(() => props.active, active => {
  if (!active) activePopover.value = ''
})
onMounted(()=>{
 window.addEventListener('keydown',keys)
 void curriculum.initialize()
})
onBeforeUnmount(()=>{pageController.abort();assistant.stopReading();clearTimeout(addabilityTimer);addabilitySerial++;window.removeEventListener('keydown',keys)})
</script>

<template>
<section class="class-assembly" aria-label="班级组卷">
 <StatePanel v-if="curriculum.loadState === 'error'" kind="error" title="教学学期暂时无法读取"
   retry-label="重新读取" @retry="curriculum.initialize()" />
 <StatePanel v-else-if="curriculum.loadState === 'ready' && !curriculum.selectedVolumeId"
   kind="empty" title="请选择教学学期" description="打开侧栏的“当前考试”，选择教学学期后查看所选班级的失分题。" />
 <StatePanel v-else-if="rosterError" kind="error" title="班级名册暂时无法读取" retry-label="重新读取" @retry="loadRoster" />
 <StatePanel v-else-if="!rosterReady || curriculum.loadState !== 'ready'" kind="loading" title="正在读取教学学期和班级…" />
 <StatePanel v-else-if="!classes.length" kind="empty" title="还没有可用的班级" description="在学生名单中补全班级后，就能按失分题配题。">
   <template #actions><AppButton :as="RouterLink" to="/settings?section=students">查看学生名单</AppButton></template>
 </StatePanel>
 <template v-else>
 <div class="ca-scope ca-panel">
  <div class="ca-scope-row">
    <div class="app-class-checkboxes" role="group" aria-label="组卷班级（可多选）">
      <span class="app-class-checkboxes__label">班级（可多选）</span>
      <TCheckbox :checked="allClassesSelected" :indeterminate="someClassesSelected"
        :disabled="!rosterReady || classes.length < 2" title="至少保留一个班级；取消全选后保留当前第一个班级"
        @change="selectAllClasses">全选</TCheckbox>
      <TCheckbox v-for="name in classes" :key="name" :checked="selectedClasses.includes(name)"
        :disabled="!rosterReady || (selectedClasses.length === 1 && selectedClasses.includes(name))"
        :title="selectedClasses.length === 1 && selectedClasses.includes(name) ? '至少保留一个班级' : undefined"
        @change="toggleClass(name)">{{ classLabel(name) }}</TCheckbox>
    </div>
    <span v-if="assistant.examResult" class="ca-muted">名册 {{ assistant.examResult.student_count }} 人</span>
    <span class="ca-scope-basis ca-muted">{{curriculum.selectedVolume?.label??'本学期'}} · 全部考试<template v-if="assistant.examState==='ready'">（{{exams.length}} 场）</template>与已发布训练</span>
    <template v-if="assistant.publicationPending && assistant.examState !== 'error'">
      <span class="ca-refresh-pill" role="status">{{exams.length || assistant.result ? '当前显示上次依据' : '等待考试依据发布'}}</span>
      <AppButton variant="secondary" size="small" :disabled="assistant.readingBasis" @click="assistant.loadExams()">更新依据</AppButton>
    </template>
    <FeedbackBanner v-if="assembly.saveState === 'error' || assembly.saveState === 'conflict'" tone="error"
      :description="assembly.message || '试卷未保存，请重试。'" />
    <FeedbackBanner v-else-if="assembly.message && assembly.saveState === 'idle'" tone="warning"
      :description="assembly.message" dismissible @dismiss="assembly.message = ''" />
    <FeedbackBanner v-else-if="actionMessage || scopeMessage" :tone="actionMessage && actionError ? 'error' : 'info'"
      :description="actionMessage || scopeMessage" :dismissible="!quickBusy" @dismiss="actionMessage = ''; scopeMessage = ''" />
    <AppButton class="ca-scope-link" variant="ghost" size="small" :as="RouterLink" :to="{ name: 'training', query: { mode: 'setup' } }">按学生薄弱点出训练</AppButton>
  </div>
 </div>
 <div class="ca-columns">
  <section class="ca-panel ca-needs">
   <header class="ca-head">
     <h2>要补的点</h2>
     <AppHelpTooltip label="清单口径与快捷键">
       <p>需关注为明显薄弱与还不稳的人数之和。优先值综合薄弱人数、掌握度、考次、难度和可能会做却失分的人数，越高越优先。得分率按最低一题从低到高排，区间包含两端。</p>
       <p>其他需关注列出本学期在所选得分率范围内没有失分原题的{{ targetLabel }}。新题可补是当前起草难度下单道同型新题最多能补到的人数，包含边界缓冲。</p>
       <p>各项按所选学生去重。会做失分指作答失分且同场全年级至少 12 名同水平同学中满分比例达 60%。8–11 人的低置信提示单列。</p>
       <p>全班巩固兼顾覆盖和步骤。减少不必要失分优先照顾可能会做却失分的学生。分层提升优先为中上和培优层选 4.5 级及以上的题。</p>
       <p>W / S 切换目标，B 开合组卷篮。聚焦目标后用 ↑ / ↓ 移动，Home / End 跳到首项或末项。</p>
     </AppHelpTooltip>
     <AssemblyDraftMenu v-model="activePopover" :busy="quickBusy" :can-draft="canQuickDraft" :hint="quickDraftHint"
       :ceiling="rules.difficulty_max" :remaining="rules.question_count - assembly.selectedQuestionCount"
       :targets="visibleInSkills.length" @generate="quickDraft" />
   </header>
   <div class="ca-body">
    <AssemblyNeedTools v-model="activePopover" v-model:group="needGroup" v-model:chapters="needChapters"
      v-model:uncovered="uncoveredOnly" :options="chapterOptions" :target-label="targetLabel"
      :exams="visibleInSkills.length" :extras="extraSkills.length" :filter-count="needFilterCount" @reset="resetNeeds">
      <div v-if="needGroup === 'exam' && visibleInSkills.length && (metricState === 'loading' || metricState === 'error')"
        class="ca-metric-state" role="status">
        <span v-if="metricState === 'loading'">{{ hasLossCounts ? '正在匹配可补的新题…' : '正在计算去重人数…' }}</span>
        <button v-else type="button" @click="metricRetry++">人数暂不可用，点击重试</button>
      </div>
    </AssemblyNeedTools>
    <div ref="leftList" class="ca-need-list">
      <button v-for="item in needRows" :key="rowKey(item)" type="button"
        v-memo="[item, rowKey(item) === selectedId, coveredCounts, sourceCounts, assistant.sort,
          assistant.state, targetLabel, priorities, metricState, targetMetrics]"
        :class="item.kind === 'fold' ? ['ca-group-fold app-disclosure app-disclosure--row', { open: item.open }]
          : ['ca-need', 'app-choice-mark', { 'is-selected': itemId(item) === selectedId }]"
        :data-target="item.kind === 'skill' ? item.item.key : undefined"
        :aria-expanded="item.kind === 'fold' ? item.open : undefined"
        :aria-pressed="item.kind === 'fold' ? undefined : itemId(item) === selectedId"
        :title="item.kind === 'skill' ? targetTitle(item.item) : item.kind === 'question' ? examTitle(item.q.session_id) : undefined"
        @click="item.kind === 'fold' ? toggleFold(item.fold) : selectItem(item)">
        <template v-if="item.kind === 'fold'">
          <ChevronDown :size="14" aria-hidden="true" />{{ item.label }}
        </template>
        <template v-else-if="item.kind === 'skill'">
          <span class="ca-need-top">
            <strong :title="item.item.name">{{ item.item.name }}</strong>
            <span v-if="coveredCounts.has(item.item.key)" class="ca-badge">已配 {{ coveredCounts.get(item.item.key) }}</span>
            <span v-if="assistant.sort === 'rate' || weaknesses.length || assistant.state !== 'loading'"
              class="ca-pill" :class="targetPill(item.item).cls">{{ targetPill(item.item).text }}</span>
          </span>
          <span class="ca-need-sub">
            <span v-if="item.item.outOfVolume">往届{{ targetLabel }} · 失分题 {{ item.item.related.length }} 道</span>
            <template v-else>
              <span v-if="item.item.extra">需关注 {{ item.item.weak ?? '—' }}</span>
              <template v-else-if="hasLossCounts || metricState !== 'loading'">
                <span>失分 {{ targetMetrics[item.item.key]?.attempted_loss_student_count ?? missingMetric }}</span>
                <span class="ca-peer">会做失分 {{ targetMetrics[item.item.key]?.avoidable_loss_count ?? missingMetric }}</span>
              </template>
              <span v-if="metricState !== 'loading'">新题可补 {{ targetMetrics[item.item.key]?.max_fit_count ?? missingMetric }}</span>
              <small v-if="item.item.related.length">{{ item.item.related.length }} 题</small>
            </template>
          </span>
        </template>
        <template v-else>
          <span class="ca-need-top">
            <strong>{{ examShortTitle(item.q.session_id) }} · {{ questionLabel(item.q.question_id) }}</strong>
            <span class="ca-pill" :class="(item.q.class_rate ?? 1) < 0.6 ? 'is-red' : 'is-amber'">{{ percent(item.q.class_rate) }}</span>
          </span>
          <span class="ca-need-sub">
            <span class="ca-need-sub-t">{{ item.q.question_type }} · 未挂{{ targetLabel }}<template v-if="!item.q.bank_question_id"> · 未关联题库 · 不能加入原题</template></span>
            <span v-if="coverage(item.q)" class="ca-badge">{{ coverage(item.q) }}</span>
          </span>
        </template>
      </button>
    </div>
    <div v-if="needFlat.length" class="ca-total">共 {{ needFlat.length }} 项</div>
    <StatePanel v-if="assistant.examState === 'ready' && !assistant.publicationPending && !needFlat.length && !examNeedSections.length"
      kind="empty" compact :title="needGroup === 'extra' ? '没有其他需关注的目标' : exams.length ? '当前范围内没有失分题' : '本学期还没有考试依据'" />
  </div></section>
  <section class="ca-panel ca-matching" aria-label="配题">
    <header class="ca-head">
      <h2>配题</h2>
      <div v-if="activeItem && !noMatchingNeed" class="ca-pt-head">
        <strong :title="activeItem.name">{{ activeItem.name }}</strong>
        <span class="ca-muted" :title="activeItem.section">{{ activeItem.section }}</span>
      </div>
      <template v-if="replacingId">
        <span role="status">{{ replacementLabel(replacingId) }}，请选择新题</span>
        <AppButton variant="ghost" size="small" @click="replacingId = null">取消换题</AppButton>
      </template>
      <span v-else-if="showCandidates && paperFull && !noClassEvidence" class="ca-muted" role="status">
        篮中已有 {{ addabilityBase.length }} 题，班级组卷目标为 {{ rules.question_count }} 题，可换题或调整题数
      </span>
    </header>
    <div ref="matchingBody" class="ca-body">
    <StatePanel v-if="noClassEvidence" kind="empty" title="所选班级本学期还没有可用于配题的考试记录"
      description="可以换一个班级，也可以直接从题库选题。组卷篮里的题目会保留。">
      <template #actions>
        <AppButton size="small" :as="RouterLink" to="/question-bank?tab=tag">去题库选题</AppButton>
        <AppButton v-if="assembly.selectedQuestionCount" size="small" variant="secondary" @click="proceed">回组卷篮排版</AppButton>
      </template>
    </StatePanel>
    <StatePanel v-else-if="noMatchingNeed" kind="empty" title="当前清单没有匹配目标"
      :description="hasNeedFilters ? '可以重置章节、得分率和配题筛选，已选试题会保留。' : '可切换目标分组或展开清单内的折叠项。'">
      <template #actions>
        <AppButton v-if="hasNeedFilters" size="small" @click="resetNeeds">重置筛选</AppButton>
        <AppButton v-if="needGroup === 'extra'" size="small" @click="needGroup = 'exam'">查看失分题</AppButton>
      </template>
    </StatePanel>
    <template v-else>
    <template v-if="activeItem">
    <div class="ca-overview">
      <dl class="ca-metrics">
        <div v-for="(n, index) in targetCounts(targetMetrics[activeItem.key], missingMetric)" :key="index">
          <dt>{{ ['作答失分', '可能会做却失分', '同型新题最多可补'][index] }}</dt>
          <dd>{{ n }}<small v-if="typeof n === 'number'"> 人</small></dd>
        </div>
      </dl>
      <div v-if="activeRatio" class="ca-mastery" :title="activeRatio.title">
        <div class="ca-mastery-track" aria-hidden="true">
          <i class="is-red" :style="{ width: activeRatio.red + '%' }" />
          <i class="is-amber" :style="{ width: activeRatio.amber + '%' }" />
        </div>
        <div class="ca-mastery-labels">
          <span><i class="is-red" />明显薄弱 {{ activeRatio.strong }}</span>
          <span><i class="is-amber" />还不稳 {{ activeRatio.unsteady }}</span>
          <span><i />有证据 {{ activeRatio.evidence }}</span>
        </div>
      </div>
      <span v-else class="ca-muted">需关注 {{ activeItem.weak ?? '—' }} 人 · 有证据 {{ activeItem.evidence ?? '—' }} 人</span>
      <button type="button" class="ca-inspect-type app-text-action"
        :disabled="!selectedClasses.length || (activeOutOfVolume && !weaknessMap.has(activeItem.key))"
        @click="inspectType(activeItem.key)">薄弱学生与卡点<ChevronRight :size="15" aria-hidden="true" /></button>
    </div>
    <div v-if="activeItem.related.length" class="ca-rel-strip">
      <span class="ca-rel-label">相关失分题</span>
      <div class="ca-rel-scroll">
        <button v-for="q in activeItem.related.slice(0,3)" :key="q.key" type="button" class="ca-rel-chip"
          :class="{'is-selected':q.key===activeOriginalKey}" :aria-pressed="q.key===activeOriginalKey"
          :title="examTitle(q.session_id)" @click="selectRelated(q)">
          <span>{{ examShortTitle(q.session_id) }}</span> {{ questionLabel(q.question_id) }} · {{ percent(q.class_rate) }}
        </button>
      </div>
      <AssemblyPopover v-if="remainingOriginals.length" v-model="activePopover" name="more" label="其他相关失分题"
        :trigger-class="'ca-rel-chip ca-rel-chip--more' + (selectedInMore ? ' is-selected' : '')">
        <template #trigger>其他 {{ remainingOriginals.length }} 道 <ChevronDown :size="14" aria-hidden="true" /></template>
        <div class="ca-rel-pop">
          <button v-for="q in remainingOriginals" :key="q.key" type="button" class="ca-rel-chip"
            :class="{ 'is-selected': q.key === activeOriginalKey }" :aria-pressed="q.key === activeOriginalKey"
            :title="examTitle(q.session_id)" @click="selectRelated(q); activePopover = ''">
            {{ examShortTitle(q.session_id) }} {{ questionLabel(q.question_id) }} · {{ percent(q.class_rate) }}
          </button>
        </div>
      </AssemblyPopover>
    </div>
    <p v-else class="ca-muted">本学期考试中无相关失分题</p></template>
    <article v-if="currentOriginal" class="ca-original">
      <Sheet v-model:open="originalOpen" @update:open="value => { if (value) activePopover = '' }">
        <header class="ca-orig-head">
          <div class="ca-orig-id">
            <strong :title="originalLabel">{{ originalLabel }}</strong>
            <span class="ca-muted">{{ currentOriginal.question_type }} · {{ currentOriginal.full_score }} 分<template v-if="originalDifficulty"> · 难度 {{ originalDifficulty }} 级</template></span>
            <span v-if="currentOriginal.attempted_loss_student_count != null">失分 {{ currentOriginal.attempted_loss_student_count }} 人</span>
            <span v-if="currentOriginal.avoidable_loss_count != null" class="ca-peer">会做失分 {{ currentOriginal.avoidable_loss_count }} 人</span>
            <span v-if="(currentOriginal.low_confidence_count ?? 0) > 0" class="ca-low-confidence"
              title="仅有 8–11 名同水平同学，未计入会做失分">低置信 {{ currentOriginal.low_confidence_count }} 人</span>
          </div>
          <SheetTrigger as-child>
            <AppButton variant="preview" size="small" class="ca-orig-preview">查看完整原题</AppButton>
          </SheetTrigger>
        </header>
        <SheetContent class="ca-original-sheet" @open-auto-focus="focusOriginalClose">
          <SheetHeader class="ca-original-sheet__head">
            <SheetTitle as="h2">完整原题</SheetTitle>
            <SheetDescription>{{ originalLabel }}</SheetDescription>
          </SheetHeader>
          <div class="ca-original-sheet__body" tabindex="0" role="region" aria-label="原题题面">
            <StatePanel v-if="originalLoadState === 'loading'" kind="loading" compact title="正在读取完整原题…" />
            <template v-else>
              <StatePanel v-if="originalLoadState === 'error'" kind="error" compact title="题库原题暂时无法读取"
                :description="originalText ? '下方显示已保存的考试题干。' : undefined" retry-label="重试" @retry="originalReload++" />
              <p v-else-if="currentOriginal.bank_question_id && !original && originalText" class="ca-orig-reading-note">
                题库原题未找到，下方显示已保存的考试题干。
              </p>
              <p v-if="originalMissingImages" class="ca-orig-reading-note">原题配图暂不可查看。</p>
              <QuestionContentRenderer :blocks="originalBlocks" :fallback="originalText"
                empty-label="暂无可显示的原题题面。" image-alt="原题配图" />
            </template>
          </div>
        </SheetContent>
      </Sheet>
      <div class="ca-orig-summary">
        <div class="ca-orig-rates">
          <dl class="ca-orig-score">
            <dt>{{ selectedClasses.length > 1 ? '合计得分率' : '本班得分率' }}</dt>
            <dd>{{ percent(currentOriginal.class_rate) }}</dd>
          </dl>
          <dl v-if="selectedClasses.length > 1 && currentOriginal.class_rates.length" class="ca-orig-classes" aria-label="分班得分率">
            <div v-for="entry in currentOriginal.class_rates" :key="entry.class_id">
              <dt>{{ classLabel(entry.class_id) }}</dt>
              <dd><b>{{ percent(entry.class_rate) }}</b><span title="有评分人数">{{ entry.student_count }} 人</span></dd>
            </div>
          </dl>
          <span v-else class="ca-muted">{{ currentOriginal.student_count }} 人有评分</span>
        </div>
        <div v-if="nzCauses.length || originalReasonCounts.length || originalCauseMessage" class="ca-orig-causes">
          <h3 v-if="nzCauses.length" class="ca-orig-cause-title">错因分布</h3>
          <div v-if="nzCauses.length" class="ca-stack" aria-hidden="true">
            <i v-for="cause in nzCauses" :key="cause.category" :style="{ background: COLORS[cause.color], flex: cause.count }" />
          </div>
          <ul v-if="nzCauses.length" class="ca-legend">
            <li v-for="cause in nzCauses" :key="cause.category">
              <i :style="{ background: COLORS[cause.color] }" aria-hidden="true" />{{ cause.category }} <b>{{ cause.count }}</b> 人
            </li>
          </ul>
          <p v-if="originalCauseMessage" class="ca-muted ca-cause-availability">{{ originalCauseMessage }}</p>
          <div v-if="originalReasonCounts.length" class="ca-causes ca-cause-reasons">
            <span v-for="entry in originalReasonCounts" :key="entry.reason" class="ca-cause-reason" :data-cause-reason="entry.reason">
              {{ causeReasonLabel(entry) }}
            </span>
          </div>
        </div>
      </div>
      <footer v-if="causeHint || originalOtherSkills.length || currentOriginal.bank_question_id" class="ca-orig-footer">
        <p v-if="causeHint" class="ca-hint">{{ causeHint }}</p>
        <div v-if="originalOtherSkills.length" class="ca-tags">
          <span v-for="skill in originalOtherSkills" :key="skill.key">{{ leaf(skill.label) }}</span>
        </div>
        <span v-if="recentDoneNote" class="ca-orig-recent ca-muted" :title="`本班最近 ${rules.recent_activity_count} 次已做过的原题，按出卷设置不重复出`">近期已做，不重复出</span>
        <div v-else-if="currentOriginal.bank_question_id" class="ca-orig-actions">
          <AppButton v-if="!assembly.draft.basket_ids.includes(currentOriginal.bank_question_id) && addabilityOf(currentOriginal.bank_question_id)?.replace_question_id"
            size="small" variant="secondary" :disabled="!canAct" :title="addabilityOf(currentOriginal.bank_question_id)!.message ?? ''"
            @click="addByReplacing(currentOriginal.bank_question_id, addabilityOf(currentOriginal.bank_question_id)!.replace_question_id!, examSource(currentOriginal))">
            {{ replacementLabel(addabilityOf(currentOriginal.bank_question_id)!.replace_question_id!) }}
          </AppButton>
          <QuestionBasketButton v-else size="small" :title="basketTitle(currentOriginal.bank_question_id)"
            :label="assembly.draft.basket_ids.includes(currentOriginal.bank_question_id) ? '原题已加入组卷篮' : '加入原题'"
            :pressed="assembly.draft.basket_ids.includes(currentOriginal.bank_question_id) || null"
            :aria-busy="isCheckingAdd(currentOriginal.bank_question_id) || undefined"
            :disabled="!canAct || assembly.draft.basket_ids.includes(currentOriginal.bank_question_id) || Boolean(addabilityOf(currentOriginal.bank_question_id)?.code) || addabilityStale(currentOriginal.bank_question_id)"
            @click="add(currentOriginal.bank_question_id, examSource(currentOriginal))" />
          <span v-if="!isInBasket(currentOriginal.bank_question_id) && addabilityOf(currentOriginal.bank_question_id)?.code"
            class="ca-block-note" :title="addabilityOf(currentOriginal.bank_question_id)!.message ?? ''">
            {{ addShortLabel(addabilityOf(currentOriginal.bank_question_id)!) }}
          </span>
        </div>
      </footer>
    </article>
    <div v-if="originalOnlyReason" class="ca-original-only">
      <span>{{ originalOnlyReason }}</span>
      <AppButton variant="secondary" size="small" :as="RouterLink" :to="{ path: '/question-bank', query: { tab: 'tag' } }">去题库选题</AppButton>
    </div>
    <div v-if="showCandidates || assistant.examState === 'error' || assistant.examState === 'loading'" class="ca-cand-bar">
      <strong v-if="showCandidates">{{ sourceMatch?.kind === 'question' ? '本问候选题' : '候选题' }}{{ candidateCountReady || candidatePool.length > 0 ? ' ' + candidatePool.length : '' }}</strong>
      <div v-if="assistant.examState === 'error'" class="ca-exam-error">
        <span class="ca-exam-error__label" role="alert">
          <CircleAlert :size="15" aria-hidden="true" />
          <span>考试依据暂时无法读取<template v-if="showCandidates && candidates.length">，当前显示上次候选题</template></span>
        </span>
        <AppButton variant="secondary" size="small" @click="assistant.loadExams()">重试读取依据</AppButton>
      </div>
      <span v-else-if="assistant.examState === 'loading'" class="ca-muted" role="status">正在读取考试依据…</span>
      <template v-if="showCandidates">
        <AppHelpTooltip v-if="candidateCountReady && assistant.result?.selection_summary" label="候选筛选说明">
          <ol>
            <li><b>初筛 {{ assistant.result.selection_summary.scope_candidate_count }} 题</b>　按目标、整题已学范围、有效资料和难度上限筛选。其中 {{ assistant.result.selection_summary.reference_reserved_count }} 道深圳参照原题留作参照，排除在自动候选外。其他地区中考题可入选。</li>
            <li><b>适合学生 {{ assistant.result.selection_summary.student_fit_count }} 题</b>　排除近期正式考试原题和至少 10% 学生近期练过的题。未到 10% 的个人训练题保留并提示人数。</li>
            <li><b>最终 {{ assistant.result.candidate_total }} 题</b>　作答形式与难度筛后有 {{ assistant.result.selection_summary.form_and_level_count }} 题，合并相似题 {{ assistant.result.selection_summary.similar_folded_count }} 道。</li>
          </ol>
          <p>其中 {{ assistant.result.selection_summary.preferred_count }} 题符合深圳考情，补弱覆盖和匹配层次相同时优先。加入试卷时核对总题数、同目标及解答题上限。</p>
        </AppHelpTooltip>
        <span v-if="candidateCountReady && candidatePool.length && sourceMatch?.kind === 'target_reference'" class="ca-focus"
          :title="sourceMatch.fallback_reason === 'no_matching_candidate' ? '本问暂无直接匹配' : '暂缺可核对的小问考点或作答依据'">
          同{{ targetLabel }}参考
        </span>
        <span v-else-if="sourceMatch?.kind === 'question' && candidates.some(c => c.match_tier === 1)" class="ca-focus">本问直击</span>
        <div class="ca-cand-controls">
          <TSelect v-if="originalDifficulty" v-select-input v-model="relative" class="app-select ca-relative" aria-label="相对难度">
            <TOption v-for="(label, key) in relativeLabels" :key="key" :value="key" :label="label" />
          </TSelect>
          <TSelect v-select-input v-model="assistant.filters.question_type" class="app-select ca-kind" aria-label="题型">
            <TOption value="" label="全部题型" />
            <TOption v-for="kind in ['选择题','多选题','填空题','解答题']" :key="kind" :value="kind" :label="kind" />
          </TSelect>
          <div class="ca-quick-filters" role="group" aria-label="候选快捷筛选">
            <button v-for="[key, label] in quickFilters" :key="key" type="button"
              :aria-pressed="!!assistant.filters[key]" @click="assistant.filters[key] = !assistant.filters[key]">{{ label }}</button>
          </div>
        </div>
      </template>
    </div>
    <template v-if="showCandidates">
    <div v-if="basketCoverage && assistant.examResult?.student_count" class="ca-coverage-line">
      <span>组卷篮 {{ assembly.draft.order_ids.length }} 题</span>
      <progress :value="basketCoverage.current" :max="assistant.examResult.student_count" aria-label="补弱覆盖人数" />
      <span>补弱覆盖 <b>{{ basketCoverage.current }}</b> / {{ assistant.examResult.student_count }} 人</span>
      <AppHelpTooltip label="补弱覆盖说明">按当前班级、原题得分率范围和整卷难度上限，统计有作答失分且直接匹配补弱题的学生。每人只计一次。单题适合人数还包括巩固、新练习等情况。</AppHelpTooltip>
    </div>
    <div v-else-if="coverageFailed" class="ca-coverage-line">补弱覆盖暂时无法读取
      <AppButton variant="ghost" size="small" @click="coverageRetry++">重试</AppButton>
    </div>
    <p v-if="busy && assistant.examState === 'ready' && assistant.state !== 'error'" role="status" class="ca-muted">正在按新的选择更新候选题…</p>
    <StatePanel v-if="assistant.state === 'error' && assistant.examState === 'ready'" kind="error" compact
      title="候选题暂时无法读取" :description="assistant.message" retry-label="重新匹配" @retry="assistant.search()" />
    <FeedbackBanner v-else-if="assistant.message" tone="warning" :description="assistant.message"
      action-label="更新候选题" @action="assistant.search()" />
    <p v-if="candidateCountReady && candidatePool.length < 5 && gapText" class="ca-gap-detail" role="status">
      筛选明细 · {{ gapText }}
    </p>
    <StatePanel v-if="candidateCountReady && !candidatePool.length" kind="empty" compact :title="candidateEmptyTitle">
      <template #actions>
        <AppButton v-if="hasCandidateFilters" size="small" @click="clearCandidateFilters">查看全部候选题</AppButton>
        <AppButton v-else size="small" :as="RouterLink" :to="{ path: '/question-bank', query: { tab: 'tag' } }">去题库选题</AppButton>
      </template>
    </StatePanel>
    <!-- Reuse the card shell by position. Dialogs and media belong to a specific question. -->
    <article v-for="(c,index) in candidates" :key="index" class="ca-candidate assistant-question question-surface" :class="{ 'is-in-basket': isInBasket(c.question_id), 'entrance-question-card': isEntranceQuestion(c.question.exam_reference) }">
      <div class="ca-candidate-main">
      <header class="ca-cand-head question-heading">
        <div class="ca-cand-title">
          <strong class="question-number">候选 {{ index + 1 }}</strong>
          <span v-if="isEntranceQuestion(c.question.exam_reference)" class="entrance-question-source">中考真题</span>
          <span class="question-meta">{{ c.question.question_type }}　难度 {{ c.difficulty ?? c.question.difficulty ?? '待定' }}<template v-if="originalDifficulty"> · {{ difficultyRelation(c.difficulty) }}</template></span>
          <span v-if="!isInBasket(c.question_id) && addabilityOf(c.question_id)?.code && !addabilityOf(c.question_id)?.replace_question_id"
            class="ca-block-note" :title="basketTitle(c.question_id)">{{addShortLabel(addabilityOf(c.question_id)!)}}</span>
          <span v-else-if="c.match_label || c.match_level" class="ca-badge" :title="c.match_label">{{ c.match_tier ? '第' + c.match_tier + '档 · ' : c.match_level ? c.match_level+'级 · ' : '' }}{{ c.match_label }}</span>
        </div>
        <div class="question-actions">
          <QuestionAnswerPreview :key="c.question_id" caption="答案" :question="c.question" :title="`候选 ${index + 1} · ${c.question.question_type || '题目'}`" />
          <AppIconButton v-if="c.similar_question_ids?.length" :icon="Files" size="small"
            :caption="similar.has(c.question_id) || similarErrors.has(c.question_id) ? '收起' : '相似题'" variant="secondary"
            :label="similar.has(c.question_id) || similarErrors.has(c.question_id) ? '收起相似题' : '查看相似题'"
            :title="'相似题 · ' + c.similar_question_ids.length + ' 题'"
            :aria-expanded="similar.has(c.question_id) || similarErrors.has(c.question_id) || similarPending.has(c.question_id)"
            :disabled="similarPending.has(c.question_id)" @click="toggleSimilarQuestions(c.question_id, c.similar_question_ids)" />
        </div>
      </header>
      <ExamReferenceBadge :assessment="c.question.exam_reference" />
      <QuestionContentRenderer :key="c.question.asset_urls.length || c.question.rich_content?.question_blocks.length ? c.question_id : 0"
        :blocks="c.question.rich_content?.question_blocks" :fallback="c.question.question_text" />
      <div v-if="c.match_reason || c.task_labels?.length" class="ca-cand-context">
        <p v-if="c.match_reason" class="ca-candidate-task">{{ c.match_reason }}</p>
        <p v-if="c.task_labels?.length" class="ca-candidate-task">练习重点　{{ c.task_labels.join('、') }}</p>
      </div>
      </div>
      <AssemblyCandidateSummary v-model="activePopover" :candidate="c"
        :covered="basketCoverage?.current" :after="basketCoverage?.after[c.question_id]"
        :replacing="Boolean(previewChanges[c.question_id])">
        <span v-if="c.similar_question_ids?.length" class="ca-figure">相似 {{ c.similar_question_ids.length }} 题</span>
        <template #actions>
          <AppButton v-if="!isInBasket(c.question_id) && addabilityOf(c.question_id)?.replace_question_id"
            size="small" variant="secondary" :disabled="!canAct" :title="basketTitle(c.question_id)"
            @click="addByReplacing(c.question_id,addabilityOf(c.question_id)!.replace_question_id!)">
            {{ replacementLabel(addabilityOf(c.question_id)!.replace_question_id!) }}
          </AppButton>
          <QuestionBasketButton v-else size="small" :pressed="isInBasket(c.question_id)"
            :caption="isInBasket(c.question_id) ? '已入篮' : replacingId ? '替换' : '入篮'"
            :label="isInBasket(c.question_id) ? '移出组卷篮' : replacingId ? '用这道题替换' : '加入组卷篮'"
            :aria-busy="isCheckingAdd(c.question_id) || undefined"
            :disabled="!isInBasket(c.question_id) && (!canAct || addabilityStale(c.question_id) || Boolean(addabilityOf(c.question_id)?.code))"
            :title="basketTitle(c.question_id)" @click="toggleCandidate(c.question_id)" />
        </template>
      </AssemblyCandidateSummary>
      <Transition name="fx-disclosure">
        <StatePanel v-if="similarPending.has(c.question_id)" kind="loading" compact title="正在读取相似题…" />
        <StatePanel v-else-if="similarErrors.has(c.question_id)" kind="error" compact title="相似题暂时无法读取"
          retry-label="重新读取" @retry="loadSimilar(c.question_id, c.similar_question_ids ?? [])" />
        <div v-else-if="similar.has(c.question_id)" class="ca-similar">
          <StatePanel v-if="!similar.get(c.question_id)?.length" kind="empty" compact title="这些相似题已不可用" />
          <article v-for="(q, i) in similar.get(c.question_id)" :key="q.id" class="question-reading">
            <header class="question-heading">
              <strong class="question-number">相似题 {{ i + 1 }}</strong>
              <span class="question-meta">{{ q.question_type }}　难度 {{ q.difficulty ?? '待定' }}</span>
              <QuestionAnswerPreview caption="答案" :question="q" :title="`相似题 ${i + 1}`" />
            </header>
            <span v-if="groupDetails.get(q.id)?.recent_student_count" class="ca-recent">近期有 {{ groupDetails.get(q.id)?.recent_student_count }} 人练过</span>
            <QuestionContentRenderer :blocks="q.rich_content?.question_blocks" :fallback="q.question_text" />
            <QuestionBasketButton v-if="assembly.draft.basket_ids.includes(q.id)" label="已加入组卷篮" caption="已入篮" size="small" disabled variant="secondary" pressed />
            <AppButton v-else-if="addabilityOf(q.id)?.replace_question_id" variant="secondary" size="small" :disabled="!canAct" :title="addabilityOf(q.id)!.message??''" @click="addByReplacing(q.id,addabilityOf(q.id)!.replace_question_id!)">{{ replacementLabel(addabilityOf(q.id)!.replace_question_id!) }}</AppButton>
            <QuestionBasketButton v-else size="small" variant="secondary" caption="入篮"
              :disabled="!canAct || Boolean(addabilityOf(q.id)?.code) || addabilityStale(q.id)"
              :title="addabilityOf(q.id)?.message ?? ''" @click="add(q.id)" />
          </article>
        </div>
      </Transition>
      <div v-if="blocked[c.question_id]" class="ca-blocked app-notice" role="status">{{blocked[c.question_id]}}<AppButton v-if="blocked[c.question_id]?.includes('同一技能')" variant="ghost" size="small" @click="replaceSkill(c.question_id)">替换</AppButton></div>
    </article>
    <AppButton v-if="hasMore" :disabled="busy" :loading="assistant.loadingMore" loading-label="正在读取更多候选题"
      variant="secondary" @click="assistant.loadMore()">显示更多候选题</AppButton></template>
    </template>
  </div></section>
 </div>
 </template>
  <TypeMasteryDrawer v-if="typeDrawerKey" v-model:open="typeDrawerOpen" :target-key="typeDrawerKey"
    :volume-id="curriculum.selectedVolumeId" :scope-class-ids="allClassesSelected ? null : selectedClasses" origin="assembly" :show-typical="false" />
 <QuestionBasketDrawer v-if="active !== false" v-model:open="basketOpen" context="class" :covered="coveredCount" :total="failingQs.length" @replace="switchSource" @proceed="proceed" @rules="emit('rules')" />
</section>
</template>
