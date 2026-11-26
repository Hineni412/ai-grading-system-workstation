<script setup lang="ts">
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, OptionGroup as TOptionGroup, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  knowledgeLeafLabel,
  type QuestionBankListItem,
  type EssayPart,
  type EssayTask,
  type QuestionSolutionEvidenceResponse,
  QUESTION_BANK_TAG_TYPES,
  questionBankApi,
  questionTypeWithSubtype,
  type CurriculumCatalog,
  type QuestionErrorPattern,
  type QuestionBankTag,
  type QuestionSkillIndex,
} from '../../api/question-bank'
import { questionBankCriteriaApi, type TrainingCriterionWorkspace } from '../../api/question-bank-criteria'
import { CAUSE_CATEGORIES } from '../../api/class-analysis'
import { useConfirm } from '../../composables/useConfirm'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppIconButton from '../design-system/AppIconButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'
import QuestionInsights from './QuestionInsights.vue'
import EssayTaskEditor from './EssayTaskEditor.vue'
import TrainingCriterionReview from './TrainingCriterionReview.vue'

const props = defineProps<{
  question: QuestionBankListItem
  inlineDetails?: boolean
  task?: { kind: 'criteria' | 'source' | 'no_link' | 'pool'; title: string; reason: string }
}>()
const emit = defineEmits<{ saved: [] }>()
const store = useQuestionBankStore()
const { confirm } = useConfirm()
const evidence = ref<QuestionSolutionEvidenceResponse | null>(null)
const criterion = ref<TrainingCriterionWorkspace | null>(null)
const evidenceError = ref('')
const editing = ref(false)
const review = ref<InstanceType<typeof TrainingCriterionReview> | null>(null)
let controller = new AbortController()
let evidenceRequest: Promise<QuestionSolutionEvidenceResponse>
let criterionRequest: Promise<TrainingCriterionWorkspace>
function loadEvidence() { return evidenceRequest }
function loadCriterion() { return criterionRequest }
watch(() => store.selectedQuestionId, (id) => {
  controller.abort()
  controller = new AbortController()
  evidence.value = null
  criterion.value = null
  evidenceError.value = ''
  editing.value = false
  if (!id) return
  const signal = controller.signal
  evidenceRequest = questionBankApi.getSolutionEvidence(id, signal)
  criterionRequest = questionBankCriteriaApi.getWorkspace(id, signal)
  void evidenceRequest.then((value) => { if (!signal.aborted) evidence.value = value })
    .catch(() => { if (!signal.aborted) evidenceError.value = '判定点关联暂时无法读取，请重新打开题目。' })
  void criterionRequest.then((value) => { if (!signal.aborted) criterion.value = value }).catch(() => {})
}, { immediate: true })
onBeforeUnmount(() => controller.abort())
const points = computed(() => evidence.value?.available ? evidence.value.evidence?.parts.flatMap((part) => part.evidence_points) ?? [] : [])
const historicalEvidenceNote = computed(() => {
  if (evidence.value?.available) return ''
  switch (evidence.value?.status) {
    case 'stale': return '题目内容已变化，旧判定点需更新。'
    case 'rejected': return '上一版判定点已驳回，请核对。'
    case 'superseded': return '这道题只有历史判定点，请核对。'
    default: return ''
  }
})
function mappedPatterns(pointId: string) {
  if (points.value.filter(point => point.evidence_point_id === pointId).length !== 1) return []
  return (store.detail?.error_patterns ?? []).filter(item => item.trigger_kind === 'step' && item.trigger_value === pointId)
}
function attributeTags(type: string) { return (store.detail?.tags ?? []).filter(tag => tag.tag_type === type).map(tag => tag.tag_value) }
function essayTaskLabel(task: EssayTask): string {
  const basis = task.basis.trim()
  const target = task.kind === '求指定量' ? basis.match(/(?:^|[。；])\s*所求对象为([^。；\n]+)/)?.[1]?.trim() || basis : ''
  return [target || task.kind, task.object, task.tool, task.grid && '格点', task.application && (task.purpose || '实际应用')]
    .filter(Boolean).join(' · ')
}
function typeLabel(label: string): string {
  return knowledgeLeafLabel(label).replace(/^题型[·：:]\s*/, '')
}
const tagRows = computed(() => {
  const detail = store.detail
  if (!detail) return [] as { key: string; label: string; cls: string; values: string[]; warning?: string }[]
  const rows: { key: string; label: string; cls: string; values: string[]; warning?: string }[] = []
  const push = (key: string, label: string, cls: string, values: string[], warning?: string) => {
    if (values.length || warning) rows.push({ key, label, cls, values, warning })
  }
  push('form', '作答形式', 'is-form', [questionTypeWithSubtype(detail.question_type, detail.tags)])
  push('main', '主题型', 'is-main', detail.labels?.primary_type ? [typeLabel(detail.labels.primary_type.label)] : [], '待归类')
  push('sub', '次题型', 'is-sub', (detail.labels?.secondary_types ?? []).map(type => typeLabel(type.label)).filter(value => value && value !== '无'))
  push('chapter', '章节', 'is-chapter', attributeTags('exam_scope').map(value => value.split('｜').join(' › ')))
  push('kp', '知识点', 'is-kp', (detail.labels?.knowledge_points ?? []).map(point => knowledgeLeafLabel(point.label)), '待补知识点')
  push('ability', '能力', 'is-ability', attributeTags('ability').map(knowledgeLeafLabel))
  push('thought', '数学思想', 'is-thought', attributeTags('thought').map(knowledgeLeafLabel))
  push('method', '解题方法', 'is-method', attributeTags('method').map(knowledgeLeafLabel))
  push('model', '数学模型', 'is-model', attributeTags('model').map(knowledgeLeafLabel))
  push('special', '特殊考法', 'is-special', attributeTags('special_type').map(knowledgeLeafLabel))
  return rows
})
const pointsSection = ref<HTMLElement | null>(null)
const tagsEditing = ref(false)
const essayDraft = ref<EssayPart[]>([])
const essayOriginal = ref<string[]>([])
const tagMessage = ref('')
const showLinks = ref(false)
const tagHeading = ref<HTMLElement | null>(null)
async function openPointsEditor() {
  editing.value = true
  await nextTick()
  pointsSection.value?.querySelector('header')?.scrollIntoView({ block: 'center' })
}
function openPropertyEditor() {
  if (tagsEditing.value || !store.detail) return
  store.replaceTagDraft(store.detail.tags)
  essayDraft.value = JSON.parse(JSON.stringify(store.detail.essay_parts ?? []))
  essayOriginal.value = essayDraft.value.map(part => JSON.stringify(part))
  tagMessage.value = ''
  tagsEditing.value = true
  void loadTypeOptions()
  if (props.task) tagHeading.value?.scrollIntoView({ block: 'center' })
}
function closePropertyEditor() {
  if (store.detail) store.replaceTagDraft(store.detail.tags)
  tagsEditing.value = false
  typeError.value = ''
}
const showPatterns = computed(() => Boolean(
  wrongOptionRows.value.length || otherPatterns.value.length || patternEdit.value || patternError.value || patternMessage.value,
))
const taskReason = computed(() => (
  props.task?.kind === 'criteria'
    ? (criterion.value?.current_version?.decision_note ?? '') || props.task.reason
    : props.task?.reason ?? ''
))
const taskNote = computed(() => {
  if (props.task?.kind === 'criteria') {
    const decisionBy = criterion.value?.current_version?.decision_by ?? ''
    return decisionBy.startsWith('model:')
      ? '退回来源：上次模型分析。模型提出了疑点，不代表判定点已确认有错；请结合原题与参考解答核对。'
      : '这是已保存的退回状态。请结合退回理由、原题与参考解答核对；确认后可选择“确认无误”或修改判定点。'
  }
  if (props.task?.kind === 'no_link') return '可修改判定点或编辑标签与小节；不处理不影响考试分数。'
  if (props.task?.kind === 'pool') return '有把握可以现在手动选题型；不选也可以，本题不计入题型掌握度，考试分数不变。'
  return ''
})
async function saveAnnotation() {
  const saved = await review.value?.saveDraft()
  if (saved) finishAnnotation()
}
function finishAnnotation() { editing.value = false; emit('saved') }
function cancelAnnotation() { review.value?.cancelDraft(); editing.value = false }

const curriculum = ref<CurriculumCatalog | null>(null)
const patternEdit = ref<QuestionErrorPattern | null>(null)
const patternName = ref('')
const patternCategory = ref('')
const patternSkill = ref('')
const patternSaving = ref(false)
const patternError = ref('')
const patternMessage = ref('')
watch(() => store.selectedQuestionId, () => {
  patternEdit.value = null
  patternName.value = ''
  patternCategory.value = ''
  patternSkill.value = ''
  patternError.value = ''
  patternMessage.value = ''
})
const selectableSkills = computed(() => store.detail?.selectable_skills ?? [])
const patternSkillOptions = computed(() => {
  const options = [...selectableSkills.value]
  const current = patternSkill.value
  if (current && !options.some((skill) => skill.key === current)) {
    options.unshift({ key: current, label: patternEdit.value?.skill_label || current })
  }
  return options
})
const availableCategories = CAUSE_CATEGORIES.filter((category) => category !== '未作答')
const wrongOptionRows = computed(() => {
  const patterns = store.detail?.error_patterns ?? []
  const letters = new Set([
    ...(store.detail?.wrong_option_letters ?? []),
    ...patterns.filter((item) => item.trigger_kind === 'option').map((item) => item.trigger_value),
  ])
  return [...letters].sort().map((letter) => ({
    letter,
    patterns: patterns.filter((item) => item.trigger_kind === 'option' && item.trigger_value === letter),
  }))
})
const otherPatterns = computed(() => (
  (store.detail?.error_patterns ?? []).filter((item) => item.trigger_kind !== 'option' && !points.value.some(point => mappedPatterns(point.evidence_point_id).some(mapped => mapped.id === item.id)))
))

function patternSource(source: string): string {
  if (source === 'teacher_edit' || source === 'teacher_confirm') return '教师调整'
  if (source === 'ai_predicted') return '题目预测'
  if (source === 'ai_pre_analysis') return '选项预分析'
  if (source === 'ai_auto') return '考后整理'
  return '已有资料'
}

function patternTrigger(item: QuestionErrorPattern): string {
  if (item.trigger_kind === 'wrong_answer') return `错误答案：${item.trigger_value}`
  if (item.trigger_kind === 'step') return `判定点：${item.trigger_value}`
  return '本题常见表现'
}

function patternSkillHint(item: QuestionErrorPattern): string {
  const labels = item.skill_labels?.length ? item.skill_labels : (item.skill_label ? [item.skill_label] : [])
  if (!labels.length) return ''
  const suffix = item.skill_source === 'teacher' ? '（教师设定）'
    : item.skill_source === 'question' ? '（由本题唯一关键步骤得出）'
    : '（由判定点得出）'
  return `关联关键步骤：${labels.join('、')}${suffix}`
}

function beginPatternEdit(item: QuestionErrorPattern): void {
  patternEdit.value = item
  patternName.value = item.pattern
  patternCategory.value = item.category ?? ''
  patternSkill.value = item.skill_key ?? ''
  patternError.value = ''
  patternMessage.value = ''
}

async function changePattern(item: QuestionErrorPattern, action: 'edit' | 'reject'): Promise<void> {
  const questionId = store.detail?.id
  if (!questionId || patternSaving.value) return
  if (action === 'reject' && !await confirm({
    title: `驳回“${item.pattern}”这条典型错法？`,
    confirmLabel: '驳回',
    danger: true,
  })) return
  if (action === 'edit' && (!patternName.value.trim() || !patternCategory.value)) return
  patternSaving.value = true
  patternError.value = ''
  patternMessage.value = ''
  try {
    const editPayload: {
      action: 'edit'
      pattern: string
      category: string
      skill_key?: string | null
    } = { action: 'edit', pattern: patternName.value.trim(), category: patternCategory.value }
    if (patternSkill.value !== (item.skill_key ?? '')) {
      editPayload.skill_key = patternSkill.value || null
    }
    const detail = await questionBankApi.editErrorPattern(
      questionId,
      item,
      action === 'edit'
        ? editPayload
        : { action },
    )
    if (store.selectedQuestionId === questionId) store.detail = detail
    patternEdit.value = null
    patternMessage.value = action === 'edit' ? '典型错法已保存。' : '典型错法已驳回。'
  } catch {
    patternError.value = '保存失败，资料可能已变化，请重新打开题目后再试。'
  } finally {
    patternSaving.value = false
  }
}
// 教材小节不单独成行显示：位置信息统一由下方"精确标定教材小节"选择器呈现，
// 选择器会同时校准教材章节（exam_scope），标签区不再重复出现两个位置标签。
// 技能（skill）由判定点归属产生，不参与手输标签编辑。
const editableTagTypes = QUESTION_BANK_TAG_TYPES.filter(
  (type) => !['student_level', 'canonical_knowledge_id', 'curriculum_section', 'skill', 'knowledge_point', 'prerequisite'].includes(type),
)
const newTagType = ref<QuestionBankTag['tag_type']>('ability')

const tagLabels: Record<string, string> = {
  ability: '能力',
  curriculum_section: '教材小节',
  error_type: '错误类型',
  exam_scope: '教材章节/考试范围',
  knowledge_point: '知识点',
  measured_skill_name: '测量技能',
  skill: '关键步骤',
  method: '解题方法',
  thought: '数学思想',
  model: '模型',
  special_type: '特殊题型/考法',
  prerequisite: '前置知识',
  student_level: '学生层级',
  sub_skill: '子技能',
  supporting_skill_name: '支撑技能',
  teaching_stage: '教学阶段',
}

const selectedSectionId = computed(() => (
  store.tagDraft.find((tag) => tag.tag_type === 'curriculum_section')?.tag_value ?? ''
))

const hasLegacySection = computed(() => (
  Boolean(selectedSectionId.value)
  && !curriculumGroups.value.some((group) => (
    group.chapter.sections.some((section) => section.id === selectedSectionId.value)
  ))
))

const curriculumGroups = computed(() => (
  (curriculum.value?.volumes ?? []).flatMap((volume) => (
    volume.chapters.map((chapter) => ({
      id: chapter.id,
      label: `${volume.label} · ${chapter.label}`,
      chapter,
    }))
  ))
))

onMounted(async () => {
  try {
    curriculum.value = await questionBankApi.getCurriculum()
  } catch {
    curriculum.value = null
  }
})

function chooseCurriculumSection(sectionId: string): void {
  const retained = store.tagDraft.filter((tag) => (
    tag.tag_type !== 'curriculum_section' && (sectionId === '' || tag.tag_type !== 'exam_scope')
  ))
  if (!sectionId) {
    store.replaceTagDraft(retained)
    return
  }
  for (const group of curriculumGroups.value) {
    const section = group.chapter.sections.find((item) => item.id === sectionId)
    if (!section) continue
    store.replaceTagDraft([
      ...retained,
      {
        tag_type: 'exam_scope',
        tag_value: group.chapter.exam_scope_values[0] ?? group.chapter.label,
        confidence: null,
      },
      { tag_type: 'curriculum_section', tag_value: section.id, confidence: null },
    ])
    return
  }
}

// 判定点编辑使用技能标签的末端操作名。
const skillLabels = computed(() => [
  ...new Set(store.tagDraft
    .filter((tag) => tag.tag_type === 'skill')
    .map((tag) => knowledgeLeafLabel(tag.tag_value).replace(/^技能·/, ''))
    .filter(Boolean)),
])

const tagKeys = new WeakMap<QuestionBankTag, number>()
let nextTagKey = 0
function tagKey(tag: QuestionBankTag): number {
  let key = tagKeys.get(tag)
  if (key === undefined) {
    key = ++nextTagKey
    tagKeys.set(tag, key)
  }
  return key
}

const tagGroups = computed(() => editableTagTypes
  .map((type) => ({
    type,
    label: tagLabels[type] || type,
    items: store.tagDraft
      .map((tag, index) => ({ tag, index }))
      .filter(({ tag }) => tag.tag_type === type),
  }))
  .filter((group) => group.items.length > 0))

function tagTone(type: QuestionBankTag['tag_type']): string {
  const tones: Partial<Record<QuestionBankTag['tag_type'], string>> = {
    knowledge_point: 'teal',
    ability: 'blue',
    exam_scope: 'amber',
    curriculum_section: 'amber',
    method: 'violet',
    thought: 'indigo',
    model: 'violet',
    special_type: 'rose',
    error_type: 'red',
    prerequisite: 'slate',
  }
  return tones[type] ?? 'slate'
}

function addTag(tagType: QuestionBankTag['tag_type'] = 'knowledge_point'): void {
  const tag: QuestionBankTag = { tag_type: tagType, tag_value: '', confidence: null }
  store.replaceTagDraft([...store.tagDraft, tag])
}

function addSelectedTag(): void {
  addTag(newTagType.value)
}

function removeTag(index: number): void {
  store.replaceTagDraft(store.tagDraft.filter((_tag, itemIndex) => itemIndex !== index))
}

function validTags(): boolean {
  return store.tagDraft.every((tag) => (
    tag.tag_value.trim().length > 0 &&
    tag.tag_value.trim().length <= 160 &&
    (
      tag.confidence === null ||
      (
        Number.isFinite(tag.confidence) &&
        tag.confidence >= 0 &&
        tag.confidence <= 1
      )
    )
  ))
}

const scope = useCurriculumScopeStore()
const typeIndex = ref<QuestionSkillIndex | null>(null)
const typeSaving = ref(false)
const primaryType = ref('')
const secondaryTypes = ref<string[]>([])
const typeError = ref('')
const responseModeLabels = { exact_objective: '客观作答', short_answer_points: '简答', process_required: '过程作答', visual_construction: '画图作答' }
function partDifficulty(partId: string) { return evidence.value?.part_assessments?.find(part => part.part_id === partId)?.difficulty ?? '待定' }
function partCorrectionNote(partId: string) {
  return evidence.value?.part_assessments?.find(part => part.part_id === partId)?.corrections
    ?.map(item => `${item.field}：原值 ${item.returned}，保存值 ${item.saved}`).join('；') ?? ''
}
const hasLinkDetails = computed(() => Object.values(evidence.value?.point_labels ?? {}).some(labels =>
  labels.prerequisites.length || (labels.skills.length && labels.knowledge.length)))
function visiblePointLabels(pointId: string) {
  const labels = evidence.value?.point_labels?.[pointId]
  if (!labels) return []
  return [
    { title: '关键步骤', values: labels.skills },
    { title: '知识点', values: showLinks.value || !labels.skills.length ? labels.knowledge : [] },
    { title: '前置', values: showLinks.value ? labels.prerequisites : [] },
  ].filter(group => group.values.length)
}
const typeGroups = computed(() => {
  const index = typeIndex.value
  if (!index) return []
  const sections = new Set(store.tagDraft.filter(tag => tag.tag_type === 'curriculum_section').map(tag => tag.tag_value))
  const chapters = curriculum.value?.volumes.find(volume => volume.id === scope.selectedVolumeId)?.chapters ?? []
  const allowed = new Set(chapters.filter(chapter => chapter.sections.some(section => sections.has(section.id)))
    .flatMap(chapter => [chapter.knowledge_id, chapter.id]))
  const savedPrimary = store.detail?.labels?.primary_type?.key ?? ''
  return index.chapters.filter(chapter => allowed.has(chapter.id) || savedPrimary.startsWith(`${chapter.id}_`))
    .map(chapter => ({ ...chapter, options: (index.types ?? []).filter(type => type.value.startsWith(`${chapter.id}_`)) }))
    .filter(chapter => chapter.options.length)
})
const secondaryTypeOptions = computed(() =>
  typeGroups.value.find(group => primaryType.value.startsWith(`${group.id}_`))?.options.filter(type => type.value !== primaryType.value) ?? [])
async function loadTypeOptions() {
  typeIndex.value = null
  typeError.value = ''
  const id = store.detail?.id
  const volumeId = scope.selectedVolumeId
  if (!id || !volumeId) return
  primaryType.value = store.detail?.labels?.primary_type?.key ?? ''
  secondaryTypes.value = store.detail?.labels?.secondary_types.map(type => type.key) ?? []
  try {
    const index = await questionBankApi.skillIndex(volumeId)
    if (tagsEditing.value && store.detail?.id === id && scope.selectedVolumeId === volumeId) typeIndex.value = index
  } catch { if (tagsEditing.value && store.detail?.id === id) typeError.value = '题型清单暂时无法读取。重新打开编辑可重试。' }
}
function changePrimaryType(key: string) {
  primaryType.value = key
  const allowed = new Set(secondaryTypeOptions.value.map(type => type.value))
  secondaryTypes.value = secondaryTypes.value.filter(value => allowed.has(value))
}
async function save() {
  const detail = store.detail
  if (!detail || typeSaving.value || !validTags()) return
  const selected = secondaryTypes.value
  const previous = detail.labels?.secondary_types.map(type => type.key) ?? []
  const changeType = typeGroups.value.length > 0 && (primaryType.value !== (detail.labels?.primary_type?.key ?? '')
    || selected.length !== previous.length || selected.some(key => !previous.includes(key)))
  const tags = store.tagDraft.map(tag => ({ ...tag, tag_value: tag.tag_value.trim() }))
  const changeTags = tags.length !== detail.tags.length || tags.some((tag, i) => {
    const old = detail.tags[i]
    return !old || tag.tag_type !== old.tag_type || tag.tag_value !== old.tag_value || tag.confidence !== old.confidence
  })
  const essayChanges = essayDraft.value.filter((part, i) => JSON.stringify(part) !== essayOriginal.value[i])
  if (essayChanges.some(part => part.tasks.some(task => !task.kind || !task.basis.trim()))) {
    typeError.value = '请为每项任务选择分类并填写题面依据。'
    return
  }
  if (changeType && !primaryType.value) return
  typeSaving.value = true
  let savedAny = false
  let revision = detail.revision
  try {
    if (changeTags) {
      store.replaceTagDraft(tags)
      if (!await store.saveTags() || store.detail?.id !== detail.id) return
      revision = store.detail.revision
      savedAny = true
    }
    if (changeType) {
      revision = (await questionBankApi.replaceQuestionTypes(detail.id, revision, primaryType.value, selected)).revision
      savedAny = true
      if (store.selectedQuestionId !== detail.id) return
    }
    if (essayChanges.length) {
      await questionBankApi.saveEssayTasks(detail.id, revision, essayChanges)
      savedAny = true
      if (store.selectedQuestionId !== detail.id) return
    }
    if (changeType || essayChanges.length) {
      tagsEditing.value = false
      await store.selectQuestion(detail.id)
      if (store.detail?.id !== detail.id) return
      evidenceRequest = questionBankApi.getSolutionEvidence(detail.id, controller.signal)
      const refreshed = await evidenceRequest
      if (store.detail?.id !== detail.id) return
      evidence.value = refreshed
    }
    tagsEditing.value = false
    typeError.value = ''
    tagMessage.value = '标签已经保存。'
    if (savedAny) emit('saved')
  } catch {
    if (store.selectedQuestionId === detail.id) typeError.value =
      (savedAny ? '已有部分修改保存。' : '') + '标签保存或最新资料读取未完成，请重新打开核对。'
  } finally { typeSaving.value = false }
}
watch(() => store.selectedQuestionId, () => {
  tagsEditing.value = false
  typeIndex.value = null
  typeError.value = ''
  showLinks.value = false
  tagMessage.value = ''
})

</script>
<template>
  <div class="qb-annotation" :class="{ 'qb-annotation--inline': inlineDetails, 'is-editing': editing || tagsEditing || patternEdit }">
    <p v-if="store.detailState === 'loading'" role="status">正在打开题目详情…</p>
    <div v-else-if="store.detailState === 'error'" role="alert">{{ store.detailError }} <AppButton variant="ghost" size="small" @click="store.selectQuestion(store.selectedQuestionId)">重新打开</AppButton></div>
    <template v-else-if="store.detail">
      <div class="qb-expanded-body">
        <div v-if="task" class="qb-task-bar" :data-kind="task.kind">
          <div class="qb-task-bar__copy">
            <strong>{{ task.title }}</strong>
            <p>{{ taskReason }}</p>
            <p v-if="taskNote" class="qb-task-bar__note">{{ taskNote }}</p>
          </div>
          <div v-if="!editing && !tagsEditing" class="qb-task-bar__actions">
            <template v-if="task.kind === 'criteria'">
              <AppButton variant="primary" size="small" @click="saveAnnotation">确认无误</AppButton>
              <AppButton variant="secondary" size="small" @click="openPointsEditor">修改判定点</AppButton>
            </template>
            <AppButton v-else-if="task.kind === 'pool'" variant="primary" size="small" :disabled="typeSaving" @click="openPropertyEditor">手动选题型</AppButton>
            <template v-else-if="task.kind === 'source' || task.kind === 'no_link'">
              <AppButton variant="primary" size="small" @click="openPointsEditor">修改判定点</AppButton>
              <AppButton variant="secondary" size="small" @click="openPropertyEditor">编辑标签与小节</AppButton>
            </template>
          </div>
        </div>
        <template v-if="!inlineDetails">
          <QuestionInsights :question="question" expandable />
          <div class="qb-expanded-stem">
            <QuestionContentRenderer :blocks="store.detail.rich_content.question_blocks" :fallback="store.detail.question_text" image-alt="题目配图" media-mode="detail" />
            <QuestionAnswerPreview :title="`第 ${store.detail.question_number || store.detail.id} 题`"
              :question="store.detail" :evidence="evidence" />
            <div v-if="task" class="qb-expanded-links">
              <template v-for="preview in store.detail.previews" :key="preview.preview_type"><AppButton v-if="preview.url" :as="'a'" variant="preview" size="small" :href="preview.url" target="_blank" rel="noopener">{{ preview.preview_type === 'question' ? '打开原卷' : '打开答案原卷' }}<span v-if="preview.page_number"> · 第 {{ preview.page_number }} 页</span></AppButton></template>
            </div>
          </div>
        </template>
        <div class="qb-expanded-columns">
          <div class="qb-expanded-main">
            <section ref="pointsSection" class="qb-evidence-summary">
              <header class="qb-section-heading">
                <h3>判定点 <small v-if="points.length">{{ points.length }} 个</small></h3>
                <div class="qb-point-actions">
                  <AppButton :aria-expanded="showLinks" v-if="hasLinkDetails && !editing" variant="disclosure" size="small" @click="showLinks = !showLinks">{{ showLinks ? '收起关联明细' : '展开关联明细' }}</AppButton>
                  <AppButton v-if="!editing && (!task || task.kind === 'pool')" variant="ghost" size="small" @click="openPointsEditor">编辑判定点</AppButton>
                  <AppButton v-if="editing" variant="ghost" size="small" @click="cancelAnnotation">取消编辑</AppButton>
                </div>
              </header>
              <p v-if="editing" class="qb-help">修改不会改写已有考试成绩与报告</p>
              <FeedbackBanner v-if="evidenceError" role="alert" tone="error" :description="evidenceError" />
              <p v-else-if="!points.length" class="qb-help">{{ historicalEvidenceNote || '尚无可用判定点，请核对判定点。' }}</p>
              <template v-for="part in evidence?.available ? evidence.evidence?.parts ?? [] : []" :key="part.part_id">
              <p v-show="!editing" class="qb-part-heading">{{ part.label || part.part_id }} · {{ responseModeLabels[part.response_mode] }} · 小问难度 {{ partDifficulty(part.part_id) }} <StatusBadge v-if="partCorrectionNote(part.part_id)" tone="warning" label="已校正" :title="partCorrectionNote(part.part_id)" /></p>
              <div v-for="(point, index) in part.evidence_points" v-show="!editing" :key="point.evidence_point_id" class="qb-evidence-row">
                <span>{{ index + 1 }}</span>
                <div><strong>{{ point.target }}</strong><span v-if="store.detail.criteria_needs_review" class="qb-review-badge">待审核</span><p v-if="point.observable_evidence !== point.target">{{ point.observable_evidence }}</p>
                  <p v-if="point.answer_kind === 'conditions'" class="qb-help">按条件判对，参考答案只是示例。</p>
                  <div v-for="group in visiblePointLabels(point.evidence_point_id)" :key="group.title" class="qb-point-links">
                    <span>{{ group.title }}</span><span>{{ group.values.join('、') }}</span>
                  </div>
                  <div v-for="item in mappedPatterns(point.evidence_point_id)" :key="item.id" class="qb-point-error"><strong>↳ {{ item.pattern }}</strong><p>{{ item.explanation }}</p><AppButton variant="ghost" size="small" @click="beginPatternEdit(item)">调整</AppButton> <AppButton class="is-danger" :disabled="patternSaving" variant="ghost" size="small" @click="changePattern(item, 'reject')">驳回</AppButton></div>
                </div>
              </div>
              </template>
              <div v-show="editing"><TrainingCriterionReview v-if="store.selectedQuestionId" ref="review" :question-id="store.selectedQuestionId" :skill-labels="skillLabels" :loader="loadCriterion" :evidence-loader="loadEvidence" @updated="criterion = $event" @saved="finishAnnotation" /></div>
            </section>
          </div>
          <div class="qb-expanded-side">
            <aside class="qb-tagpanel" aria-label="题目标签">
              <div ref="tagHeading" class="qb-section-heading"><h3>题目标签</h3>
                <AppButton v-if="!tagsEditing && (!task || task.kind === 'criteria')" variant="ghost" size="small" @click="openPropertyEditor">编辑标签</AppButton>
              </div>
              <div v-if="!tagsEditing" class="qb-tagpanel__rows">
                <div v-for="row in tagRows.slice(0, 1)" :key="row.key" class="qb-tagpanel__row"><span class="qb-tagpanel__label">{{ row.label }}</span>
                  <div v-if="row.values.length" class="qb-tagpanel__values"><span v-for="value in row.values" :key="value" class="qb-dim-tag" :class="row.cls" :title="value">{{ value }}</span></div>
                  <span v-else class="qb-warning">{{ row.warning }}</span>
                </div>
                <div class="qb-tagpanel__row"><span class="qb-tagpanel__label">难度</span>
                  <div class="qb-tagpanel__values"><span class="qb-dim-tag is-diff">难度 {{ store.detail.difficulty || '待定' }}</span><meter min="1" max="10" :value="Number(store.detail.difficulty) || 1" /><small v-for="part in (evidence?.part_assessments?.length ?? 0) > 1 ? evidence?.part_assessments : []" :key="part.part_id" class="qb-help"> · {{ part.part_id }}：{{ part.difficulty ?? '待定' }}</small></div>
                </div>
                <details v-if="store.detail.essay_parts?.length" class="qb-essay-facts"><summary>逐问解答任务</summary>
                  <div v-for="part in store.detail.essay_parts" :key="part.part_id" class="qb-tagpanel__row">
                    <strong class="qb-tagpanel__label">{{ part.label }}</strong><div>
                      <p v-for="(task, index) in part.tasks" :key="index" :title="task.kind === '求指定量' ? task.basis : undefined">
                        {{ essayTaskLabel(task) }}
                        <template v-if="task.kind !== '求指定量'"><br><small class="qb-help">{{ task.basis }}</small></template>
                      </p>
                      <small v-if="part.pending_reason" class="qb-warning">{{ part.pending_reason }}</small>
                      <small v-if="part.source" class="qb-help">{{ ({ manual: '教师修订', ai: 'AI 判断', local: '本地整理' } as Record<string, string>)[part.source] }}</small>
                    </div>
                  </div>
                </details>
                <div v-for="row in tagRows.slice(1)" :key="row.key" class="qb-tagpanel__row"><span class="qb-tagpanel__label">{{ row.label }}</span>
                  <div v-if="row.values.length" class="qb-tagpanel__values"><span v-for="value in row.values" :key="value" class="qb-dim-tag" :class="row.cls" :title="value">{{ value }}</span></div>
                  <span v-else class="qb-warning">{{ row.warning }}</span>
                </div>
                <div v-if="!selectedSectionId" class="qb-tagpanel__row"><span class="qb-tagpanel__label">教材小节</span><span class="qb-warning">小节待标定</span></div>
              </div>
              <fieldset v-if="tagsEditing" class="qb-property-editor" :disabled="typeSaving" aria-label="编辑题目标签">
                <EssayTaskEditor v-if="store.detail.question_type === '解答题'" v-model="essayDraft" />
                <div v-if="typeGroups.length" class="qb-type-editor">
                  <label>主题型<TSelect v-select-input :value="primaryType" @change="changePrimaryType($event as string)" class="app-select" aria-label="主题型"><TOption value="" label="请选择题型" /><TOptionGroup v-for="group in typeGroups" :key="group.id" :label="group.label"><TOption v-for="type in group.options" :key="type.value" :value="type.value" :label="(type.label)" /></TOptionGroup></TSelect></label>
                  <fieldset><legend>次题型，最多 2 个</legend><p v-if="!secondaryTypeOptions.length" class="qb-help">与主题型同章的次题型。</p><TCheckbox v-for="type in secondaryTypeOptions" :key="type.value" :checked="secondaryTypes.includes(type.value)" @change="checked => secondaryTypes = checked ? [...secondaryTypes, type.value] : secondaryTypes.filter(value => value !== type.value)" :value="type.value" :disabled="secondaryTypes.length >= 2 && !secondaryTypes.includes(type.value)">{{ type.label }}</TCheckbox></fieldset>
                </div>
                  <p v-else-if="typeIndex" class="qb-help">本册暂无与当前小节对应的题型。</p>
                  <div class="qb-tag-add">
                    <TSelect v-select-input class="app-select" v-model="newTagType" aria-label="要添加的标签类别">
                      <TOption v-for="type in editableTagTypes" :key="type" :value="type" :label="(tagLabels[type] || type)" />
                    </TSelect>
                    <AppButton type="button" variant="ghost" size="small" @click="addSelectedTag">添加</AppButton>
                  </div>

                <label v-if="curriculum" class="qb-section-picker">
                  <span>精确标定教材小节</span>
                  <TSelect v-select-input class="app-select"
                    :value="selectedSectionId"
                    @change="chooseCurriculumSection($event as string)"
                  >
                    <TOption value="" label="待标定（不猜测）" />
                    <TOptionGroup
                      v-for="group in curriculumGroups"
                      :key="group.id"
                      :label="group.label"
                    >
                      <TOption
                        v-for="section in group.chapter.sections"
                        :key="section.id"
                        :value="section.id"
                       :label="(section.label)" />
                    </TOptionGroup>
                  </TSelect>

                  <small v-if="hasLegacySection" class="qb-help">
                    当前教材小节来自旧版目录，目录中已找不到，请重新选择。
                  </small>
                </label>

                <div v-if="tagGroups.length" class="qb-tag-editor">
                  <div
                    v-for="group in tagGroups"
                    :key="group.type"
                    class="qb-tag-group"
                    :data-tone="tagTone(group.type)"
                  >
                    <div class="qb-tag-group__heading">
                      <strong>{{ group.label }}</strong>
                    </div>
                    <div class="qb-tag-group__items">
                      <div
                        v-for="{ tag, index } in group.items"
                        :key="tagKey(tag)"
                        class="qb-tag-chip"
                      >
                        <input class="app-input"
                          v-model="tag.tag_value"
                          maxlength="160"
                          :aria-label="`${group.label}标签值`"
                          placeholder="标签值"
                        ><AppIconButton :label="`移除${tag.tag_value || group.label}标签`"
                          @click="removeTag(index)"
                         icon="close" />
                      </div>
                    </div>
                  </div>
                </div>
                <p v-else-if="store.tagDraft.length" class="qb-help">
                  当前没有可手动编辑的属性标签。
                </p>
                <p v-else class="qb-help">当前没有标签。</p>
                <div class="qb-point-actions">
                  <AppButton variant="primary" :disabled="typeSaving || !validTags() || (typeGroups.length > 0 && !!store.detail.labels?.primary_type && !primaryType)" @click="save">{{ typeSaving ? '正在保存…' : '保存标签' }}</AppButton>
                  <AppButton variant="ghost" :disabled="typeSaving" @click="closePropertyEditor">取消</AppButton>
                </div>
              </fieldset>
              <FeedbackBanner v-if="typeError" role="alert" tone="error" :description="typeError" />
              <FeedbackBanner v-if="tagsEditing && store.writeMessage && store.writeState !== 'idle'" role="alert" tone="error" :description="store.writeMessage" />
              <FeedbackBanner v-else-if="tagMessage" role="status" tone="info" :description="tagMessage" />
            </aside>
            <section v-if="showPatterns" class="qb-paper-section qb-patterns" aria-labelledby="qb-patterns-title">
              <header class="qb-section-heading">
                <div>
                  <h3 id="qb-patterns-title">本题典型错法</h3>
                </div>
              </header>
              <p v-if="patternEdit" class="qb-help">修改不会改写已有考试成绩与报告。</p>
              <div v-if="wrongOptionRows.length" class="qb-patterns__group">
                <h4>错误选项</h4>
                <div v-for="row in wrongOptionRows" :key="row.letter" class="qb-patterns__option">
                  <strong class="qb-patterns__letter">{{ row.letter }}</strong>
                  <div class="qb-patterns__content">
                    <p v-if="!row.patterns.length" class="qb-help">暂无该选项的错法说明</p>
                    <div v-for="item in row.patterns" :key="item.id" class="qb-patterns__item">
                      <div class="qb-patterns__text">
                        <strong>{{ item.pattern }}</strong>
                        <p v-if="item.explanation">{{ item.explanation }}</p>
                        <p v-if="patternSkillHint(item)" class="qb-patterns__meta">{{ patternSkillHint(item) }}</p>
                        <p class="qb-patterns__meta">{{ item.category || '未分类' }} · {{ patternSource(item.source) }} · {{ item.has_evidence ? '已有实际作答记录' : '尚无实际作答记录' }}</p>
                      </div>
                      <div class="qb-patterns__actions">
                        <AppButton type="button" variant="ghost" size="small" @click="beginPatternEdit(item)">调整</AppButton>
                        <AppButton class="is-danger" type="button" :disabled="patternSaving" variant="ghost" size="small" @click="changePattern(item, 'reject')">驳回</AppButton>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
              <div v-if="otherPatterns.length" class="qb-patterns__group">
                <h4>其他典型错法</h4>
                <div v-for="item in otherPatterns" :key="item.id" class="qb-patterns__item">
                  <div class="qb-patterns__text">
                    <strong>{{ item.pattern }}</strong>
                    <p v-if="item.explanation">{{ item.explanation }}</p>
                    <p v-if="patternSkillHint(item)" class="qb-patterns__meta">{{ patternSkillHint(item) }}</p>
                    <p class="qb-patterns__meta">{{ item.category || '未分类' }} · {{ patternTrigger(item) }} · {{ patternSource(item.source) }} · {{ item.has_evidence ? '已有实际作答记录' : '尚无实际作答记录' }}</p>
                  </div>
                  <div class="qb-patterns__actions">
                    <AppButton type="button" variant="ghost" size="small" @click="beginPatternEdit(item)">调整</AppButton>
                    <AppButton class="is-danger" type="button" :disabled="patternSaving" variant="ghost" size="small" @click="changePattern(item, 'reject')">驳回</AppButton>
                  </div>
                </div>
              </div>
              <p v-if="!wrongOptionRows.length && !otherPatterns.length" class="qb-help">本题暂无典型错法。</p>
              <div v-if="patternEdit" class="qb-patterns__editor">
                <h4>调整典型错法</h4>
                <label>错法名称<input class="app-input" v-model="patternName" maxlength="80"></label>
                <label>错误大类<TSelect v-select-input class="app-select" v-model="patternCategory"><TOption value="" label="请选择" /><TOption v-for="category in availableCategories" :key="category" :value="category" :label="(category)" /></TSelect></label>
                <label>关联关键步骤<TSelect v-select-input class="app-select" v-model="patternSkill"><TOption value="" label="不关联" /><TOption v-for="skill in patternSkillOptions" :key="skill.key" :value="skill.key" :label="(skill.label)" /></TSelect></label>
                <p v-if="patternEdit.skill_source === 'criterion' && (patternEdit.skill_labels?.length || patternEdit.skill_label)" class="qb-help">
                  当前关键步骤由判定点得出；选择其他关键步骤将作为教师设定保存。
                </p>
                <div class="qb-patterns__actions">
                  <AppButton type="button" variant="ghost" size="small" @click="patternEdit = null">取消</AppButton>
                  <AppButton variant="primary" :disabled="patternSaving || !patternName.trim() || !patternCategory" @click="changePattern(patternEdit, 'edit')">{{ patternSaving ? '正在保存…' : '保存错法' }}</AppButton>
                </div>
              </div>
              <FeedbackBanner v-if="patternError" role="alert" tone="error" :description="patternError" />
              <FeedbackBanner v-if="patternMessage" role="status" tone="info" :description="patternMessage" />
            </section>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.qb-part-heading { margin: 6px 0 2px; padding: 4px 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.qb-type-editor { display: grid; gap: 10px; margin: 0 0 12px; }
.qb-type-editor fieldset { max-height: 180px; overflow: auto; border: 1px solid var(--color-border-subtle); }
.qb-type-editor fieldset label { display: block; font-size: var(--font-size-caption); }
.qb-task-bar { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 14px 16px; border: 1px solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-subtle); }
.qb-task-bar[data-kind="criteria"], .qb-task-bar[data-kind="source"], .qb-task-bar[data-kind="no_link"] { border-color: var(--color-warning); }
.qb-task-bar[data-kind="pool"] { border-color: var(--color-info); background: var(--color-info-subtle); }
.qb-task-bar__copy { min-width: 0; }
.qb-task-bar__copy strong { font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); }
.qb-task-bar__copy p { margin: 4px 0 0; font-size: var(--font-size-caption); line-height: 1.7; color: var(--color-text-secondary); overflow-wrap: anywhere; }
.qb-task-bar__note { color: var(--color-text-muted); }
.qb-task-bar__actions { display: flex; flex: none; gap: 8px; }
</style>
