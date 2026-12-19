<script setup lang="ts">
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import {
  knowledgeLeafLabel,
  skillLeafLabel,
  type ManualSkillGap,
  type QuestionBankListItem,
  type EssayTask,
  type QuestionSolutionEvidenceResponse,
  questionBankApi,
  questionTypeWithSubtype,
  type QuestionErrorPattern,
} from '../../api/question-bank'
import type { TrainingCriterionWorkspace } from '../../api/question-bank-criteria'
import { ApiError } from '../../api/errors'
import { CAUSE_CATEGORIES } from '../../api/class-analysis'
import { useConfirm } from '../../composables/useConfirm'
import { useQuestionBankStore } from '../../stores/question-bank'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionTeachingProgress from './QuestionTeachingProgress.vue'
import GenerationTraining from './GenerationTraining.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'
import QuestionHtmlBlock from './QuestionHtmlBlock.vue'
import QuestionInsights from './QuestionInsights.vue'
import TrainingCriterionReview from './TrainingCriterionReview.vue'
import type { ManualSkillReview, TodoKind } from './repair-workflow'

const props = defineProps<{
  question: QuestionBankListItem | null
  inlineDetails?: boolean
  task?: { kind: TodoKind; title: string; reason: string; skillReview?: ManualSkillReview }
}>()
const emit = defineEmits<{ saved: [id: number, skill?: string]; reload: [] }>()
const store = useQuestionBankStore()
const { confirm } = useConfirm()
const evidence = ref<QuestionSolutionEvidenceResponse | null>(null)
const criterion = ref<TrainingCriterionWorkspace | null>(null)
const evidenceError = ref('')
const editing = ref(false)
const review = ref<InstanceType<typeof TrainingCriterionReview> | null>(null)
let controller = new AbortController()
let evidenceRequest: Promise<QuestionSolutionEvidenceResponse>
function loadEvidence() { return evidenceRequest }
// Start both reads together, including when the current question is reloaded.
watch([() => store.selectedQuestionId, () => store.detailState], ([id, state], [previous]) => {
  if (id && id === previous && state !== 'loading') return
  controller.abort()
  controller = new AbortController()
  evidence.value = null
  criterion.value = null
  evidenceError.value = ''
  editing.value = false
  if (!id) return
  const signal = controller.signal
  evidenceRequest = questionBankApi.getSolutionEvidence(id, signal)
  void evidenceRequest.then((value) => { if (!signal.aborted) evidence.value = value })
    .catch(() => { if (!signal.aborted) evidenceError.value = '判定点关联暂时无法读取，请重新打开题目。' })
}, { immediate: true })
onBeforeUnmount(() => controller.abort())
const points = computed(() => evidence.value?.available ? evidence.value.evidence?.parts.flatMap((part) => part.evidence_points) ?? [] : [])
const historicalEvidenceNote = computed(() => {
  if (evidence.value?.available) return ''
  switch (evidence.value?.status) {
    case 'stale': return '题目内容已变化，旧判定点需更新。'
    case 'rejected': return '上一版判定点已驳回。'
    case 'superseded': return '这道题只有历史判定点。'
    default: return ''
  }
})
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
const skillReview = computed(() => props.task?.skillReview)
const skillGaps = computed(() => {
  const task = skillReview.value
  const response = evidence.value
  if (!task || !response?.available || response.evidence_version_id !== task.version) return []
  return task.gaps.filter(gap => {
    const part = response.evidence?.parts[gap.part_number - 1]
    return part?.part_id === gap.part_id && part.evidence_points[gap.point_number - 1]?.evidence_point_id === gap.point_id
  })
})
function gapAt(partId: string, pointId: string) {
  return skillGaps.value.find(gap => gap.part_id === partId && gap.point_id === pointId)
}
const selectedSkills = ref<Record<string, string>>({})
const savingSkill = ref('')
const skillError = ref('')
const skillOptions = computed(() => {
  const used = new Set(Object.values(evidence.value?.point_labels ?? {}).flatMap(row => row.skills))
  return (skillReview.value?.catalog.options ?? []).map(({ key, label }) => {
    const name = skillLeafLabel(label)
    const chapter = label.split(/[｜|/]/).slice(0, -1).join(' · ')
    return { value: key, label: chapter ? `${name} · ${chapter}` : name, used: used.has(name) }
  }).sort((a, b) => Number(b.used) - Number(a.used))
})
const gapIndex = ref(0)
const gapTitle = computed(() => {
  const gap = skillGaps.value[gapIndex.value]
  if (!gap || skillGaps.value.length < 2) return props.task?.reason
  return `第 ${gap.part_number} 问第 ${gap.point_number} 个判定点缺少关键步骤（${gapIndex.value + 1} / ${skillGaps.value.length}）`
})
function locateGap(index: number) {
  const rows = pointsSection.value?.querySelectorAll<HTMLElement>('.qb-skill-gap')
  if (!rows?.length) return
  gapIndex.value = index % rows.length
  const row = rows[gapIndex.value]
  const pane = row?.closest<HTMLElement>('.qb-todo-pane')
  if (!row || !pane) return
  const top = pane.querySelector('.qb-task-bar')?.clientHeight ?? 0
  pane.scrollTop += row.getBoundingClientRect().top - pane.getBoundingClientRect().top - top - 23
}
watch(() => skillGaps.value.map(g => g.point_id).join(','), async ids => {
  selectedSkills.value = {}
  savingSkill.value = ''
  skillError.value = ''
  if (ids) { await nextTick(); locateGap(0) }
})
async function saveSkill(gap?: ManualSkillGap) {
  const task = skillReview.value
  const question = store.detail
  const key = gap && selectedSkills.value[gap.point_id]
  if (!question || question.id !== props.question?.id || !gap || !task || !key || savingSkill.value) return
  savingSkill.value = gap.point_id
  skillError.value = ''
  try {
    await questionBankApi.fillSkillLink(question.id, question.revision, task.version, task.catalog.release_id, gap, key)
    const label = task.catalog.options.find(option => option.key === key)?.label
    emit('saved', question.id, label ? skillLeafLabel(label) : '关键步骤')
  } catch (cause) {
    savingSkill.value = ''
    skillError.value = cause instanceof ApiError && cause.status === 409
      ? '题目或词表已更新，请重新读取后核对。'
      : cause instanceof ApiError && cause.status === 422
        ? '此关键步骤已不可用，请重新读取后选择。'
        : '暂时无法确认保存结果，请重新读取后核对。'
  }
}
async function openPointsEditor() {
  editing.value = true
  await nextTick()
  pointsSection.value?.querySelector('header')?.scrollIntoView({ block: 'center' })
}
const showPatterns = computed(() => Boolean(
  wrongOptionRows.value.length || store.detail?.error_patterns?.length || patternEdit.value || patternError.value || patternMessage.value,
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
  if (props.task?.kind === 'no_link') return '可核对并修改判定点。不处理不影响考试分数。'
  return ''
})
async function saveAnnotation() {
  const saved = await review.value?.saveDraft()
  if (saved) finishAnnotation()
}
function finishAnnotation() {
  editing.value = false
  if (props.question) emit('saved', props.question.id)
}
async function cancelAnnotation() {
  review.value?.cancelDraft()
  editing.value = false
  if (skillReview.value) { await nextTick(); locateGap(gapIndex.value) }
}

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
const pointPatterns = computed(() => {
  // 题内编号重复时保留在其他错法里，避免把同一条错法归到多个小问。
  const locations = new Map<string, string | null>()
  if (evidence.value?.available) {
    for (const part of evidence.value.evidence?.parts ?? []) {
      part.evidence_points.forEach((point, index) => {
        const id = point.evidence_point_id
        locations.set(id, locations.has(id) ? null : `${part.label || part.part_id} · 判定点 ${index + 1}`)
      })
    }
  }
  const mapped = new Map<string, QuestionErrorPattern[]>()
  const other: QuestionErrorPattern[] = []
  for (const item of store.detail?.error_patterns ?? []) {
    if (item.trigger_kind === 'option') continue
    if (item.trigger_kind !== 'step' || !locations.get(item.trigger_value)) {
      other.push(item)
      continue
    }
    const group = mapped.get(item.trigger_value) ?? []
    group.push(item)
    mapped.set(item.trigger_value, group)
  }
  const rows = Array.from(locations).flatMap(([id, label]) =>
    (mapped.get(id) ?? []).map(item => ({ item, label })))
  return { rows, other }
})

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

const patternInput = ref<HTMLInputElement | null>(null)
let patternEditButton: HTMLElement | null = null
function cancelPatternEdit() {
  patternEdit.value = null
  patternEditButton?.focus()
  patternEditButton = null
}
function beginPatternEdit(item: QuestionErrorPattern): void {
  patternEditButton = document.activeElement instanceof HTMLElement ? document.activeElement : null
  patternEdit.value = item
  void nextTick(() => patternInput.value?.focus())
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
const hasCurriculumSection = computed(() =>
  store.detail?.tags.some(tag => tag.tag_type === 'curriculum_section' && tag.tag_value))
const skillLabels = computed(() => [
  ...new Set(attributeTags('skill')
    .map(value => knowledgeLeafLabel(value).replace(/^技能·/, ''))
    .filter(Boolean)),
])

const responseModeLabels = { exact_objective: '客观作答', short_answer_points: '简答', process_required: '过程作答', visual_construction: '画图作答' }
function partDifficulty(partId: string) { return evidence.value?.part_assessments?.find(part => part.part_id === partId)?.difficulty ?? '待定' }
function partCorrectionNote(partId: string) {
  return evidence.value?.part_assessments?.find(part => part.part_id === partId)?.corrections
    ?.map(item => `${item.field}：原值 ${item.returned}，保存值 ${item.saved}`).join('；') ?? ''
}
const pointLabels = computed(() => evidence.value?.point_labels ?? {})
</script>
<template>
  <div class="qb-annotation" :class="{ 'qb-annotation--inline': inlineDetails, 'is-editing': editing || patternEdit }">
    <StatePanel v-if="store.detailState === 'loading'" compact kind="loading" title="正在打开题目详情…" />
    <StatePanel v-else-if="store.detailState === 'error'" compact kind="error" :title="store.detailError || '题目详情暂时无法读取'" retry-label="重新打开" @retry="store.selectQuestion(store.selectedQuestionId)" />
    <template v-else-if="store.detail && question">
      <div class="qb-expanded-body">
        <div v-if="task && skillReview" class="qb-task-bar qb-skill-task" :data-kind="task.kind">
          <div class="qb-task-bar__copy">
            <strong>{{ gapTitle }}</strong>
            <p v-if="editing">修改判定点不会补上关键步骤。返回缺项后可选择并保存关联。</p>
            <p v-else-if="skillError" role="alert">{{ skillError }}</p>
            <p v-else-if="evidence && !skillGaps.length" role="alert">判定点已变化，请重新读取题目。</p>
            <p v-else>在标出的判定点下选择并保存。没有合适的可以先跳过，不影响考试成绩。</p>
          </div>
          <AppButton v-if="editing" variant="secondary" size="small" @click="cancelAnnotation">返回缺项</AppButton>
          <AppButton v-else-if="skillError || evidenceError || (evidence && !skillGaps.length)"
            variant="secondary" size="small" @click="emit('reload')">重新读取</AppButton>
          <AppButton v-else variant="secondary" size="small" :disabled="!skillGaps.length" @click="locateGap(gapIndex + 1)">
            {{ skillGaps.length > 1 ? '下一处缺项' : '定位缺项' }}
          </AppButton>
        </div>
        <div v-else-if="task" class="qb-task-bar" :data-kind="task.kind">
          <div class="qb-task-bar__copy">
            <strong>{{ task.title }}</strong>
            <p>{{ taskReason }}</p>
            <p v-if="taskNote" class="qb-task-bar__note">{{ taskNote }}</p>
          </div>
          <div v-if="!editing && task.kind !== 'pool'" class="qb-task-bar__actions">
            <template v-if="task.kind === 'criteria'">
              <AppButton variant="primary" size="small" @click="saveAnnotation">确认无误</AppButton>
              <AppButton variant="secondary" size="small" @click="openPointsEditor">修改判定点</AppButton>
            </template>
            <AppButton v-else variant="primary" size="small" @click="openPointsEditor">修改判定点</AppButton>
          </div>
        </div>
        <div v-if="!inlineDetails" class="qb-expanded-stem">
          <QuestionContentRenderer :blocks="store.detail.rich_content.question_blocks" :fallback="store.detail.question_text" image-alt="题目配图" />
          <QuestionAnswerPreview :title="`第 ${store.detail.question_number || store.detail.id} 题`"
            :question="store.detail" :evidence="evidence" />
          <div v-if="task" class="qb-expanded-links">
            <template v-for="preview in store.detail.previews" :key="preview.preview_type"><AppButton v-if="preview.url" :as="'a'" variant="preview" size="small" :href="preview.url" target="_blank" rel="noopener">{{ preview.preview_type === 'question' ? '打开原卷' : '打开答案原卷' }}<span v-if="preview.page_number"> · 第 {{ preview.page_number }} 页</span></AppButton></template>
          </div>
        </div>
        <QuestionInsights :question="question" :mode="inlineDetails ? 'detail' : 'full'" />
        <div class="qb-expanded-columns">
          <div class="qb-expanded-main">
            <GenerationTraining v-if="store.detail.generation_training" :notes="store.detail.generation_training" />
            <section ref="pointsSection" class="qb-evidence-summary">
              <header class="qb-section-heading">
                <h3>判定点 <small v-if="points.length">{{ points.length }} 个</small></h3>
                <AppButton v-if="editing" variant="ghost" size="small" @click="cancelAnnotation">取消编辑</AppButton>
                <AppButton v-else-if="skillReview" variant="ghost" size="small" :disabled="!!savingSkill" @click="openPointsEditor">修改判定点</AppButton>
              </header>
              <p v-if="editing" class="qb-help">修改不会改写已有考试成绩与报告</p>
              <FeedbackBanner v-if="evidenceError" role="alert" tone="error" :description="evidenceError" />
              <p v-else-if="!points.length" class="qb-help">{{ historicalEvidenceNote || '尚无可用判定点。' }}</p>
              <template v-for="part in evidence?.available ? evidence.evidence?.parts ?? [] : []" :key="part.part_id">
              <p v-show="!editing" class="qb-part-heading">{{ part.label || part.part_id }} · {{ responseModeLabels[part.response_mode] }} · 小问难度 {{ partDifficulty(part.part_id) }} <StatusBadge v-if="partCorrectionNote(part.part_id)" tone="warning" label="已校正" :title="partCorrectionNote(part.part_id)" /></p>
              <div v-for="(point, index) in part.evidence_points" v-show="!editing" :key="point.evidence_point_id"
                class="qb-evidence-row" :class="{ 'qb-skill-gap': gapAt(part.part_id, point.evidence_point_id) }">
                <span>{{ index + 1 }}</span>
                <div>
                  <div class="qb-point-title">
                    <strong><QuestionHtmlBlock :text="point.target" inline wrap typeset-text /></strong>
                    <span v-if="store.detail.criteria_needs_review" class="qb-review-badge">待审核</span>
                  </div>
                  <p v-if="point.observable_evidence !== point.target"><QuestionHtmlBlock :text="point.observable_evidence" inline wrap typeset-text /></p>
                  <p v-if="point.answer_kind === 'conditions'" class="qb-help">按条件判对，参考答案只是示例。</p>
                  <div v-if="gapAt(part.part_id, point.evidence_point_id)" class="qb-skill-fill">
                    <span>关键步骤</span>
                    <TSelect v-select-input v-model="selectedSkills[point.evidence_point_id]" aria-label="选择关键步骤"
                      :options="skillOptions" :scroll="{ type: 'virtual', rowHeight: 36, threshold: 60 }"
                      filterable clearable placeholder="输入关键词或选择已有步骤" :disabled="!!savingSkill" />
                    <AppButton variant="primary" size="small" :disabled="!!savingSkill || !selectedSkills[point.evidence_point_id]"
                      :loading="savingSkill === point.evidence_point_id" loading-label="正在保存"
                      @click="saveSkill(gapAt(part.part_id, point.evidence_point_id))">保存关联</AppButton>
                  </div>
                  <div v-if="pointLabels[point.evidence_point_id]?.skills.length || pointLabels[point.evidence_point_id]?.knowledge.length"
                    class="qb-tagpanel__values qb-point-links">
                    <span v-if="pointLabels[point.evidence_point_id]?.skills.length" class="qb-tagpanel__label">关键步骤</span>
                    <span v-for="value in pointLabels[point.evidence_point_id]?.skills" :key="value" class="qb-dim-tag is-key-step">{{ value }}</span>
                    <span v-for="value in pointLabels[point.evidence_point_id]?.knowledge" :key="value" class="qb-dim-tag is-kp">
                      <span class="sr-only">知识点：</span>{{ value }}
                    </span>
                  </div>
                </div>
              </div>
              </template>
              <div v-if="task && store.selectedQuestionId && (editing || task.kind === 'criteria')" v-show="editing">
                <TrainingCriterionReview ref="review" :question-id="store.selectedQuestionId" :skill-labels="skillLabels" :evidence-loader="loadEvidence"
                  :save-together="store.saveCriterionReview" @updated="criterion = $event" @saved="finishAnnotation" />
              </div>
            </section>
          </div>
          <div class="qb-expanded-side">
            <aside class="qb-tagpanel" aria-label="题目标签">
              <div class="qb-section-heading"><h3>题目标签</h3></div>
              <div class="qb-tagpanel__rows">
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
                <div v-if="!hasCurriculumSection" class="qb-tagpanel__row"><span class="qb-tagpanel__label">教材小节</span><span class="qb-warning">小节待标定</span></div>
                <QuestionTeachingProgress v-if="store.detail.teaching_progress" :key="store.detail.id" :question="store.detail" />
              </div>
            </aside>
            <section v-if="showPatterns" class="qb-paper-section qb-patterns" aria-labelledby="qb-patterns-title">
              <header class="qb-section-heading">
                <div>
                  <h3 id="qb-patterns-title">本题典型错法 <small v-if="store.detail.error_patterns?.length">{{ store.detail.error_patterns.length }} 条</small></h3>
                </div>
                <FeedbackBanner v-if="patternError" role="alert" tone="error" :description="patternError" />
                <FeedbackBanner v-if="patternMessage" role="status" tone="info" :description="patternMessage" />
              </header>
              <p v-if="patternEdit" class="qb-help">修改不会改写已有考试成绩与报告。</p>
              <div v-for="{ item, label } in pointPatterns.rows" :key="item.id" class="qb-patterns__item qb-point-error">
                <div class="qb-patterns__location">
                  <span>{{ label }}</span>
                  <span v-if="item.skill_source === 'teacher'">{{ patternSkillHint(item) }}</span>
                  <span v-else>{{ pointLabels[item.trigger_value]?.skills.join('、') || patternSkillHint(item) }}</span>
                </div>
                <div class="qb-patterns__actions">
                  <AppButton type="button" variant="ghost" size="small" @click="beginPatternEdit(item)">调整</AppButton>
                  <AppButton class="is-danger" type="button" :disabled="patternSaving" variant="ghost" size="small" @click="changePattern(item, 'reject')">驳回</AppButton>
                </div>
                <div class="qb-patterns__text">
                  <strong>{{ item.pattern }}</strong>
                  <p v-if="item.explanation">{{ item.explanation }}</p>
                </div>
              </div>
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
              <div v-if="pointPatterns.other.length" class="qb-patterns__group">
                <h4>其他典型错法</h4>
                <div v-for="item in pointPatterns.other" :key="item.id" class="qb-patterns__item">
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
              <p v-if="!wrongOptionRows.length && !store.detail.error_patterns?.length" class="qb-help">本题暂无典型错法。</p>
              <div v-if="patternEdit" class="qb-patterns__editor">
                <h4>调整典型错法</h4>
                <label>错法名称<input ref="patternInput" class="app-input" v-model="patternName" maxlength="80"></label>
                <label>错误大类<TSelect v-select-input class="app-select" v-model="patternCategory"><TOption value="" label="请选择" /><TOption v-for="category in availableCategories" :key="category" :value="category" :label="(category)" /></TSelect></label>
                <label>关联关键步骤<TSelect v-select-input class="app-select" v-model="patternSkill"><TOption value="" label="不关联" /><TOption v-for="skill in patternSkillOptions" :key="skill.key" :value="skill.key" :label="(skill.label)" /></TSelect></label>
                <p v-if="patternEdit.skill_source === 'criterion' && (patternEdit.skill_labels?.length || patternEdit.skill_label)" class="qb-help">
                  当前关键步骤由判定点得出；选择其他关键步骤将作为教师设定保存。
                </p>
                <div class="qb-patterns__actions">
                  <AppButton type="button" variant="ghost" size="small" @click="cancelPatternEdit">取消</AppButton>
                  <AppButton variant="primary" :disabled="!patternName.trim() || !patternCategory"
                    :loading="patternSaving" loading-label="正在保存错法" @click="changePattern(patternEdit, 'edit')">保存错法</AppButton>
                </div>
              </div>
            </section>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.qb-part-heading {
  margin: var(--space-2) 0 2px;
  padding: var(--space-1) var(--space-2);
  background: var(--color-bg-subtle);
  border-radius: var(--radius-tag);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
}
.qb-task-bar { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; padding: 14px 16px; border: 1px solid var(--color-border-default); border-radius: var(--radius-control); background: var(--color-bg-subtle); }
.qb-task-bar[data-kind="criteria"], .qb-task-bar[data-kind="source"], .qb-task-bar[data-kind="no_link"] { border-color: var(--color-warning-mark); }
.qb-task-bar[data-kind="pool"] { border-color: var(--color-info); background: var(--color-info-subtle); }
.qb-task-bar__copy { min-width: 0; }
.qb-task-bar__copy strong { font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); }
.qb-task-bar__copy p { margin: 4px 0 0; font-size: var(--font-size-caption); line-height: 1.7; color: var(--color-text-secondary); overflow-wrap: anywhere; }
.qb-task-bar__note { color: var(--color-text-muted); }
.qb-task-bar__actions { display: flex; flex: none; gap: 8px; }
.qb-skill-task { align-items: center; padding: 10px 14px; box-shadow: 0 0 0 12px var(--card); }
.qb-skill-task [role="alert"] { color: var(--color-warning); }
.qb-evidence-row.qb-skill-gap { border-inline-start: 3px solid var(--color-warning-mark); padding: 10px; background: var(--color-warning-subtle); }
.qb-skill-fill { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--space-2); align-items: center; margin-top: var(--space-2); }
.qb-skill-fill > span { color: var(--color-warning); font-weight: var(--font-weight-semibold); }
.qb-skill-fill .app-select { min-width: 0; width: 100%; }
</style>
