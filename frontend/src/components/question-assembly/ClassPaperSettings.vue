<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { createTrainingFromAssembly, defaultPaperRules, type PaperRules } from '../../api/assembly'
import { TRAINING_QUESTION_COUNT_MIN, TRAINING_QUESTION_COUNT_MAX, validPaperQuestionCount } from '../../api/paper-rules'
import { useAssemblyStore } from '../../stores/assembly'
import AppButton from '../design-system/AppButton.vue'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '../ui/sheet'
import { useAssemblyEdits } from './assembly-edits'

const emit = defineEmits<{ close: [] }>()
const assembly = useAssemblyStore()
const router = useRouter()
const { edit } = useAssemblyEdits()
const rules = computed(() => {
  const current = assembly.draft.practice_rules
  return current && typeof current === 'object' ? current : defaultPaperRules()
})
const settings = ref({ ...rules.value })
const changed = computed(() => Object.entries(settings.value).some(([key, value]) =>
  value !== rules.value[key as keyof PaperRules]))
const busy = ref(false)
const message = ref('')
const targetLabel = computed(() => {
  const kind = assembly.draft.assembly_context?.target_kind
  return kind === 'type' ? '题型' : kind === 'knowledge' ? '知识点' : kind === 'mixed' ? '训练目标' : '关键步骤'
})
const rangeError = computed(() => {
  const value = settings.value
  const integer = (n: number, min: number, max = Infinity) => Number.isInteger(n) && n >= min && n <= max
  if (!validPaperQuestionCount(value.purpose, value.question_count)) {
    return value.purpose === 'training'
      ? `训练卷题数须为 ${TRAINING_QUESTION_COUNT_MIN}–${TRAINING_QUESTION_COUNT_MAX} 的整数。` : '每卷题数须为正整数。'
  }
  if (!integer(value.difficulty_max, 1, 10)) return '难度上限须为 1–10 的整数。'
  if (!integer(value.max_questions_per_skill, 1, value.question_count)) return `同一${targetLabel.value}的题数上限须为 1–${value.question_count} 的整数。`
  if (!integer(value.max_written_questions, 0, value.question_count)) return `解答题上限须为 0–${value.question_count} 的整数。`
  if (!integer(value.recent_activity_count, 0)) return '近期原题排除次数须为非负整数。'
  return ''
})

function changePurpose(purpose: PaperRules['purpose']) {
  const current = settings.value
  if (current.question_count === defaultPaperRules(current.purpose).question_count) {
    current.question_count = defaultPaperRules(purpose).question_count
  }
  current.purpose = purpose
  message.value = ''
}

const trainingIssue = computed(() => {
  if (rangeError.value) return rangeError.value
  if (!assembly.draft.assembly_context?.class_ids.length) return '请先在班级组卷中选班并配题。'
  if (!validPaperQuestionCount('training', assembly.selectedQuestionCount))
    return `训练卷需要 ${TRAINING_QUESTION_COUNT_MIN}–${TRAINING_QUESTION_COUNT_MAX} 道题。`
  if (changed.value) return '请先保存班级出卷设置。'
  return assembly.draft.rule_violations?.[0]?.message ?? ''
})

async function save() {
  if (busy.value || rangeError.value) return
  busy.value = true
  message.value = ''
  try {
    const ok = await edit('修改班级设置', () => assembly.saveClassDraft({
      ...assembly.draft, practice_rules: { ...settings.value },
    }))
    if (!ok) message.value = assembly.message || '班级出卷设置未保存，请重试。'
    else if (settings.value.purpose === 'handout') emit('close')
    else settings.value = { ...rules.value }
  } finally {
    busy.value = false
  }
}

async function generate() {
  if (busy.value || trainingIssue.value) return
  busy.value = true
  message.value = ''
  try {
    if (!await assembly.whenSaved() || trainingIssue.value) {
      message.value = assembly.message || '请检查班级设置后重试。'
      return
    }
    const draft = await createTrainingFromAssembly({
      class_ids: assembly.draft.assembly_context?.class_ids ?? [],
      draft_revision: assembly.draft.revision,
      rules: rules.value,
    })
    assembly.rememberTrainingDraft(draft.draft_id)
    await router.push({ path: '/training', query: { mode: 'paper', draft: draft.draft_id } })
  } catch {
    message.value = '训练卷未生成，请核对试卷与出卷设置后重试。'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Sheet open @update:open="!$event && emit('close')">
    <SheetContent class="class-paper-settings">
      <SheetHeader>
        <SheetTitle>班级出卷设置</SheetTitle>
        <SheetDescription>组卷篮已选 {{ assembly.selectedQuestionCount }} 题。班级选题规则仅用于班级配题和生成训练卷。</SheetDescription>
      </SheetHeader>
      <div class="app-segmented" role="group" aria-label="出卷用途">
        <button v-for="purpose in (['handout', 'training'] as const)" :key="purpose" :disabled="busy"
          :aria-pressed="settings.purpose === purpose" :class="{ 'is-active': settings.purpose === purpose }"
          @click="changePurpose(purpose)">{{ purpose === 'training' ? '训练卷' : '讲义' }}</button>
      </div>
      <p v-if="settings.purpose === 'training'">回收批改会产生模型费用，批改前在训练页确认。结果更新学生掌握度，考试分数保持不变。</p>
      <p v-else>讲义可在「整理与出卷」下载，仅供打印。</p>
      <fieldset class="assembly-rules-grid" :disabled="busy" aria-label="出卷限制" @input="message = ''">
        <label>每卷题数<input v-model.number="settings.question_count" class="app-input" aria-label="每卷题数" type="number" :min="settings.purpose === 'training' ? TRAINING_QUESTION_COUNT_MIN : 1" :max="settings.purpose === 'training' ? TRAINING_QUESTION_COUNT_MAX : undefined"></label>
        <label>难度上限<input v-model.number="settings.difficulty_max" class="app-input" aria-label="难度上限" type="number" min="1" max="10"></label>
        <label>同一{{ targetLabel }}最多<input v-model.number="settings.max_questions_per_skill" class="app-input" :aria-label="`同一${targetLabel}最多`" type="number" min="1" :max="settings.question_count"></label>
        <label>解答题最多<input v-model.number="settings.max_written_questions" class="app-input" aria-label="解答题最多" type="number" min="0" :max="settings.question_count"></label>
        <label>近期原题排除次数<input v-model.number="settings.recent_activity_count" class="app-input" aria-label="近期原题排除次数" type="number" min="0"><small>0 = 不排除</small></label>
      </fieldset>
      <p v-if="message || rangeError" role="alert">{{ message || rangeError }}</p>
      <p v-else-if="settings.purpose === 'training' && trainingIssue" role="status">{{ trainingIssue }}</p>
      <p v-else-if="!changed && assembly.draft.practice_rules" role="status">班级出卷设置已保存。</p>
      <div class="class-paper-actions">
        <AppButton variant="ghost" :disabled="busy" @click="settings = defaultPaperRules(); message = ''">恢复默认</AppButton>
        <AppButton variant="secondary" :disabled="busy || !!rangeError || (!changed && !!assembly.draft.practice_rules)"
          @click="save">保存设置</AppButton>
        <template v-if="settings.purpose === 'training'">
          <AppButton v-if="assembly.trainingDraftId && !changed" variant="secondary" :as="RouterLink"
            :to="{ path: '/training', query: { mode: 'paper', draft: assembly.trainingDraftId } }">继续这张训练卷</AppButton>
          <AppButton variant="primary" :disabled="busy || !!trainingIssue || assembly.saveState !== 'idle'"
            @click="generate">生成训练卷</AppButton>
        </template>
      </div>
    </SheetContent>
  </Sheet>
</template>

<style scoped>
.class-paper-settings[data-slot="sheet-content"] { width: 460px; max-width: none; padding: var(--space-6); overflow-y: auto; }
.class-paper-settings p { color: var(--color-text-secondary); font-size: var(--font-size-caption); margin: 0; }
.class-paper-settings p[role="alert"] { color: var(--color-danger); }
.app-segmented > button { flex: 1; }
.assembly-rules-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; padding: 0; border: 0; }
.assembly-rules-grid label { display: grid; gap: 4px; min-width: 0; font-size: var(--font-size-caption); }
.assembly-rules-grid input { width: 100%; }
.class-paper-actions { display: flex; gap: var(--space-2); flex-wrap: wrap; justify-content: flex-end; }
</style>
