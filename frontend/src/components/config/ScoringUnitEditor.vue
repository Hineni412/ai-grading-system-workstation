<script setup lang="ts">
import { X } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import { computed, ref, watch } from 'vue'
import ScoringEvidenceEditor from './ScoringEvidenceEditor.vue'
import {
  evidenceError, evidenceInput, evidenceSignature, mergeStepDrafts, pointDraft,
  restoredStep, stepDraft, type ScoringPartDraft,
} from './scoring-evidence-draft'

import type {
  ConfigEditorCommand,
  ConfigEditorRow,
} from '../../api/config-workspace'

const props = withDefaults(defineProps<{
  questionId: string
  rows?: ConfigEditorRow[]
  disabled?: boolean
  scoreReviewRequired?: boolean
  command?: Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }>
}>(), {
  rows: () => [],
  disabled: false,
  scoreReviewRequired: false,
})

const emit = defineEmits<{
  command: [command: ConfigEditorCommand]
  retry: [questionId: string]
  close: []
}>()

const localParts = ref<ScoringPartDraft[]>([])
const validationError = ref('')
const selectedSteps = ref<string[]>([])
const expandedStep = ref('')
const applied = ref(false)
let originalEvidence = ''
let nextPartNumber = 1
let nextStepNumber = 1
const bankVersion = computed(() => props.rows.find(row => row.evidence)?.evidence?.version_id ?? null)
const syncEvidence = computed(() => bankVersion.value !== null && evidenceSignature(localParts.value) !== originalEvidence)
const expectedTotal = computed(() => props.rows.some(row => row.score === null)
  ? props.rows[0]?.question_max_score ?? null : props.rows.reduce((total, row) => total + (row.score ?? 0), 0))
const draftTotal = computed(() => localParts.value.some(part => partTotal(part) === null) ? null : localParts.value.reduce(
  (total, part) => total + part.steps.reduce((subtotal, step) => subtotal + Number(step.score || 0), 0),
  0,
))
const stepCount = computed(() => localParts.value.reduce((total, part) => total + part.steps.length, 0))
const manualValidationError = computed(() => {
  if (localParts.value.length === 0) return '至少保留一个小问。'
  if (localParts.value.some((part) => part.steps.length === 0)) return '每个小问至少保留一个步骤点。'
  const steps = localParts.value.flatMap((part) => part.steps)
  if (steps.some((step) => !Number.isFinite(step.score))) {
    return '每个步骤点都需要填写有效数字分值。'
  }
  if (steps.some((step) => !step.core_goal.trim())) return '每个步骤点都需要填写评分目标。'
  if (syncEvidence.value) {
    for (const part of localParts.value) {
      for (const [index, step] of part.steps.entries()) {
        if (step.evidence) {
          const issue = evidenceError(step.evidence)
          if (issue) return issue
          const earlier = new Set(part.steps.slice(0, index).flatMap(item => [item.step_id, ...(item.evidence?.pointIds ?? [])]))
          if (step.evidence.depends_on.some(id => !earlier.has(id))) return '有判定点仍依赖已删除的步骤，请重新选择前置步骤。'
        }
      }
    }
  }
  return ''
})

function resetParts(): void {
  const grouped = new Map<string, ScoringPartDraft>()
  for (const row of props.rows) {
    let part = grouped.get(row.part_id)
    if (!part) {
      part = { part_id: row.part_id, steps: [] }
      grouped.set(row.part_id, part)
    }
    const step = stepDraft(row, props.scoreReviewRequired)
    if (row.step_id === '未拆评分点' || row.step_id === '整题') step.step_id = `S${part.steps.length + 1}`
    if (row.core_goal === '未拆评分点' || row.core_goal === '整题') step.core_goal = ''
    part.steps.push(step)
  }
  localParts.value = grouped.size > 0
    ? [...grouped.values()]
    : [{ part_id: 'P1', steps: [{ step_id: 'S1', score: 0, core_goal: '', source_step_ids: [], evidence: null }] }]
  originalEvidence = evidenceSignature(localParts.value)
  if (props.command) {
    localParts.value = props.command.parts.map(part => ({ part_id: part.part_id,
      steps: part.steps.map(step => restoredStep(step, props.rows.filter(row => row.part_id === part.part_id))) }))
  }
  nextPartNumber = Math.max(0, ...localParts.value.map(part => Number(part.part_id.match(/P(\d+)/)?.[1] ?? 0))) + 1
  nextStepNumber = Math.max(0, ...localParts.value.flatMap(part => part.steps.map(step => Number(step.step_id.match(/^S(\d+)$/)?.[1] ?? 0)))) + 1
  validationError.value = ''
  selectedSteps.value = []
  expandedStep.value = ''
  applied.value = Boolean(props.command)
}

function addPart(): void {
  localParts.value.push({
    part_id: `P${nextPartNumber++}`,
    steps: [{ step_id: 'S1', score: 0, core_goal: '', source_step_ids: [], evidence: null }],
  })
}

function removePart(index: number): void {
  if (localParts.value.length <= 1) return
  localParts.value.splice(index, 1)
}

function addStep(partIndex: number): void {
  const part = localParts.value[partIndex]
  if (!part) return
  const stepId = `S${nextStepNumber++}`
  part.steps.push({ step_id: stepId, score: 0, core_goal: '', source_step_ids: [],
    evidence: bankVersion.value ? pointDraft([]) : null })
  expandedStep.value = `${part.part_id}/${stepId}`
  applied.value = false
}

function removeStep(partIndex: number, stepIndex: number): void {
  const part = localParts.value[partIndex]
  if (!part || part.steps.length <= 1) return
  part.steps.splice(stepIndex, 1)
  const dependent = part.steps.find(step => step.evidence?.depends_on.some(id =>
    !part.steps.some(item => item.step_id === id || item.evidence?.pointIds.includes(id))))
  if (dependent) expandedStep.value = `${part.part_id}/${dependent.step_id}`
  applied.value = false
}

function mergeSelected(partIndex: number): void {
  const part = localParts.value[partIndex]
  if (!part) return
  const indexes = part.steps.map((step, index) => selectedSteps.value.includes(`${part.part_id}/${step.step_id}`) ? index : -1)
    .filter(index => index >= 0)
  const first = indexes[0]
  if (first === undefined || indexes.length < 2 || indexes.some((value, index) => value !== first + index)) {
    validationError.value = '请选择同一小问内至少两个相邻步骤。'
    return
  }
  const steps = part.steps.slice(first, first + indexes.length)
  if (steps.some(step => step.evidence && evidenceError(step.evidence))) {
    validationError.value = '请先补全选中步骤的判定条件与冲突选择。'
    return
  }
  const merged = mergeStepDrafts(steps, `S${nextStepNumber++}`)
  part.steps.splice(first, indexes.length, merged)
  selectedSteps.value = []
  expandedStep.value = `${part.part_id}/${merged.step_id}`
  validationError.value = ''
  applied.value = false
}

function dependencies(part: ScoringPartDraft, stepIndex: number): { id: string; label: string }[] {
  const available = part.steps.slice(0, stepIndex).flatMap((step, index) => {
    const ids = step.evidence?.pointIds.length ? step.evidence.pointIds : [step.step_id]
    return ids.map(id => ({ id, label: `步骤 ${index + 1}：${step.core_goal}` }))
  })
  for (const id of part.steps[stepIndex]?.evidence?.depends_on ?? []) {
    if (!available.some(option => option.id === id)) available.push({ id, label: '原前置步骤已删除，请取消勾选或改选' })
  }
  return available
}

function partTotal(part: ScoringPartDraft): number | null {
  if (part.steps.some(step => step.score === null || !Number.isFinite(step.score))) return null
  return part.steps.reduce((total, step) => total + Number(step.score || 0), 0)
}

function applyStructure(): void {
  if (manualValidationError.value) {
    validationError.value = manualValidationError.value
    return
  }
  validationError.value = ''
  emit('command', {
    kind: 'replace_question_structure',
    question_id: props.questionId,
    ...(syncEvidence.value && bankVersion.value ? { sync_evidence: {
      operation_id: crypto.randomUUID().replace(/-/g, ''), evidence_version_id: bankVersion.value,
    } } : {}),
    parts: localParts.value.map((part) => ({
      part_id: part.part_id,
      steps: part.steps.map((step) => ({
        step_id: step.step_id,
        score: Number(step.score),
        core_goal: step.core_goal.trim(),
        ...(syncEvidence.value && step.evidence ? {
          source_step_ids: [...step.source_step_ids], evidence: evidenceInput(step.evidence),
        } : {}),
      })),
    })),
  })
  applied.value = true
}

watch(
  () => [props.questionId, props.rows, props.scoreReviewRequired, props.command] as const,
  resetParts,
  { immediate: true, deep: true },
)
</script>

<template>
  <section class="scoring-unit-editor" :aria-labelledby="`scoring-unit-${questionId}`" @input="applied = false">
    <header class="scoring-unit-editor__header">
      <div>
        <h3 :id="`scoring-unit-${questionId}`">{{ questionId }} 解答题结构</h3>
        <span class="scoring-unit-editor__summary">{{ localParts.length }} 小问 · {{ stepCount }} 个步骤点</span>
      </div>
      <div class="scoring-unit-editor__total" :class="{ 'is-invalid': Boolean(manualValidationError) }">
        <span>本题合计</span>
        <strong>{{ draftTotal ?? '待确定' }} / {{ expectedTotal ?? '待确定' }} 分</strong>
      </div>
    </header>

    <p v-if="scoreReviewRequired" class="scoring-unit-editor__review app-notice" role="alert">
      AI 已只重试本题。请逐项确认步骤并重新赋分，保存本题结构后才能完成确认。
    </p>

    <div class="scoring-unit-editor__parts">
      <article v-for="(part, partIndex) in localParts" :key="partIndex" class="scoring-unit-editor__part">
        <header>
          <div class="scoring-unit-editor__part-title">
            <strong>第 {{ partIndex + 1 }} 小问</strong>
            <span>{{ part.steps.length }} 个步骤点 · {{ partTotal(part) ?? '待确定' }} 分</span>
          </div>
          <AppButton
            type="button"
            :disabled="disabled || Boolean(bankVersion) || localParts.length <= 1"
            :aria-label="`删除第 ${partIndex + 1} 小问`"
            class="is-danger" variant="ghost" size="small" @click="removePart(partIndex)"
          >删除小问</AppButton>
        </header>
        <div class="scoring-unit-editor__merge-bar">
          <span>勾选相邻步骤后合并，合并分值可再调整。</span>
          <AppButton type="button" size="small" variant="ghost" :disabled="disabled || selectedSteps.filter(key => key.startsWith(`${part.part_id}/`)).length < 2"
            :aria-label="`合并第 ${partIndex + 1} 小问选中步骤`" @click="mergeSelected(partIndex)">合并选中步骤</AppButton>
        </div>
        <div class="scoring-unit-editor__step-grid">
          <div v-for="(step, stepIndex) in part.steps" :key="step.step_id" class="scoring-unit-editor__step"
            :class="{ 'is-expanded': expandedStep === `${part.part_id}/${step.step_id}` && step.evidence }">
          <div class="scoring-unit-editor__step-card">
            <input v-model="selectedSteps" class="scoring-unit-editor__pick" type="checkbox" :value="`${part.part_id}/${step.step_id}`"
              :disabled="disabled" :aria-label="`选择第 ${partIndex + 1} 小问步骤 ${stepIndex + 1}`">
            <strong class="scoring-unit-editor__step-title">步骤 {{ stepIndex + 1 }}</strong>
            <label class="scoring-unit-editor__goal">
              <span class="sr-only">评分目标</span>
              <textarea class="app-input"
                v-model="step.core_goal"
                rows="1"
                :disabled="disabled"
                :aria-label="`${questionId} 第 ${partIndex + 1} 小问步骤 ${stepIndex + 1} 评分目标`"
                placeholder="输入这个步骤的得分条件"
              />
            </label>
            <label class="scoring-unit-editor__score">
              <span class="sr-only">分值</span>
              <input class="app-input"
                v-model.number="step.score"
                type="number"
                step="any"
                :disabled="disabled"
                :aria-label="`${questionId} 第 ${partIndex + 1} 小问步骤 ${stepIndex + 1} 分值`"
              >
              <span>分</span>
            </label>
            <AppIconButton size="compact"
              type="button"
              class="scoring-unit-editor__remove-step is-danger"
              :disabled="disabled || part.steps.length <= 1 || (Boolean(bankVersion) && step.source_step_ids.length > 0)"
              :label="`删除第 ${partIndex + 1} 小问步骤 ${stepIndex + 1}`"
              @click="removeStep(partIndex, stepIndex)"
            ><X :size="16" aria-hidden="true" /></AppIconButton>
          </div>
          <button v-if="step.evidence" type="button" class="scoring-unit-editor__inspect app-disclosure app-disclosure--caret" :disabled="disabled"
            :aria-expanded="expandedStep === `${part.part_id}/${step.step_id}`"
            @click="expandedStep = expandedStep === `${part.part_id}/${step.step_id}` ? '' : `${part.part_id}/${step.step_id}`">核对判定点{{ evidenceError(step.evidence) ? ' · 待补全或选择' : '' }}</button>
          <Transition name="fx-disclosure">
            <ScoringEvidenceEditor v-if="step.evidence && expandedStep === `${part.part_id}/${step.step_id}`"
              v-model="step.evidence" :disabled="disabled" :dependencies="dependencies(part, stepIndex)" />
          </Transition>
          </div>
          <button type="button" class="scoring-unit-editor__add-step" :disabled="disabled" @click="addStep(partIndex)">
            ＋ 添加步骤点
          </button>
        </div>
      </article>
    </div>

    <button type="button" class="scoring-unit-editor__add-part" :disabled="disabled || Boolean(bankVersion)" @click="addPart">
      ＋ 添加小问
    </button>
    <p v-if="bankVersion" class="scoring-evidence__note">本题的小问与题面保持对应。已有步骤通过合并调整，新增后尚未保存的步骤可以删除。</p>
    <p v-if="validationError || manualValidationError" role="alert">
      {{ validationError || manualValidationError }}
    </p>
    <p v-if="applied" class="scoring-evidence__note" role="status">本题修改已应用。点击“保存评分依据”后，题库与本场判定资料一并更新。</p>
    <p v-else-if="draftTotal !== null && expectedTotal !== null && Math.abs(draftTotal - expectedTotal) > 0.000001" class="scoring-unit-editor__warning" role="status">
      本题由 {{ expectedTotal }} 分调整为 {{ draftTotal }} 分，可以按当前人工设置保存。
    </p>
    <footer class="scoring-unit-editor__actions">
      <AppButton
        type="button"
        name="取消结构调整"
        variant="ghost" size="small" @click="emit('close')"
      >取消</AppButton>
      <AppButton
        type="button"
        name="单题AI重试"
        :disabled="disabled"
        variant="secondary" size="small" @click="emit('retry', questionId)"
      >AI 只重试这道题</AppButton>
      <AppButton
        type="button"
        name="保存本题结构"
        :disabled="disabled || Boolean(manualValidationError)"
        variant="primary" @click="applyStructure"
      >应用本题修改</AppButton>
    </footer>
  </section>
</template>
