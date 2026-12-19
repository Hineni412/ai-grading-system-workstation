<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'

import { useAssemblyStore } from '../../stores/assembly'
import { defaultPaperRules } from '../../api/assembly'
import { validPaperQuestionCount } from '../../api/paper-rules'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AssemblyPaperSheet from '../question-assembly/AssemblyPaperSheet.vue'
import { basketSummary, type BasketSummary } from '../../composables/workspace-dock'
import '../../styles/question-assembly.css'

const props = defineProps<{ open: boolean; context: 'class' | 'bank'; covered?: number; total?: number }>()
const emit = defineEmits<{ 'update:open': [open: boolean]; replace: [id: number]; proceed: []; rules: [] }>()

const assembly = useAssemblyStore()
const { confirm } = useConfirm()

const rules = computed(() => (
  props.context === 'class' && typeof assembly.draft.practice_rules === 'object' && assembly.draft.practice_rules
    ? assembly.draft.practice_rules
    : null
))
const isTraining = computed(() => rules.value?.purpose === 'training')
const minutes = computed(() => assembly.orderedQuestions.reduce(
  (sum, question) => sum + (/选择/.test(question.question_type ?? '') ? 2 : question.question_type === '填空题' ? 3 : 8),
  0,
))
const counts = computed(() => assembly.orderedQuestions.reduce(
  (result, question) => {
    if (/选择/.test(question.question_type || '')) result.choice += 1
    else if (question.question_type === '填空题') result.fill += 1
    else result.essay += 1
    return result
  },
  { choice: 0, fill: 0, essay: 0 },
))
const difficultyText = computed(() => {
  const values = assembly.orderedQuestions
    .map((question) => Number(question.difficulty))
    .filter((value) => Number.isFinite(value) && value > 0)
  if (!values.length) return '—'
  return `${Math.min(...values)}–${Math.max(...values)}`
})
const unmetRules = computed(() => {
  if (!rules.value) return 0
  const codes = new Set((assembly.draft.rule_violations ?? []).map((violation) => violation.code))
  let unmet = codes.size
  if (isTraining.value && !validPaperQuestionCount('training', assembly.selectedQuestionCount)) unmet += 1
  return unmet
})

const visited = ref(false)
watch([() => props.open, () => assembly.selectedQuestionCount > 0], ([open, hasQuestions]) => {
  if (!open) {
    // 空篮没有卷面位置需要保留。避免首次加题时在已收起的浮窗里构建整张试卷。
    if (!hasQuestions) visited.value = false
    return
  }
  visited.value = true
  if (assembly.loadState === 'idle') void assembly.load()
}, { immediate: true })

const summary = computed<BasketSummary>(() => {
  const unsaved = assembly.saveState === 'conflict' || assembly.saveState === 'error'
  const failed = assembly.loadState === 'error'
  return {
    count: assembly.selectedQuestionCount,
    limit: rules.value?.question_count ?? (props.context === 'class' ? defaultPaperRules().question_count : undefined),
    minutes: minutes.value,
    title: assembly.draft.title || '未命名试卷',
    status: failed ? '读取失败' : unsaved ? '未保存' : assembly.saveState === 'saving' ? '保存中'
      : assembly.loadState === 'loading' ? '读取中' : '',
    warning: failed || unsaved,
  }
})
watch(summary, value => { basketSummary.value = value }, { immediate: true })
onBeforeUnmount(() => {
  if (basketSummary.value === summary.value) {
    basketSummary.value = null
    emit('update:open', false)
  }
})

function openRules(): void {
  emit('update:open', false)
  emit('rules')
}

function replaceQuestion(id: number): void {
  emit('replace', id)
  emit('update:open', false)
}

function proceed(): void {
  emit('update:open', false)
  emit('proceed')
}

async function clear(): Promise<void> {
  if (!await confirm({
    title: `清空组卷篮中的 ${assembly.selectedQuestionCount} 道题？`,
    message: '题库题目仍保留。',
    confirmLabel: '清空',
    danger: true,
  })) return
  await assembly.save({
    ...assembly.draft,
    basket_ids: [],
    order_ids: [],
    sections: assembly.draft.sections.map((section) => ({ ...section, question_ids: [] })),
    practice_rules: false,
    assembly_context: null,
    title: assembly.draft.assembly_context?.title_generated ? '' : assembly.draft.title,
  })
}
</script>

<template>
  <Teleport v-if="visited" to="#workspace-basket">
    <div class="assembly-basket__scroll">
      <StatePanel v-if="assembly.loadState === 'loading'" compact kind="loading" title="正在读取组卷篮…" />
      <StatePanel v-else-if="assembly.loadState === 'error'" compact kind="error" title="组卷篮暂时无法读取" retry-label="重试" @retry="assembly.load()" />
      <template v-else>
        <FeedbackBanner v-if="assembly.message && (context === 'class' || assembly.saveState !== 'idle')" tone="warning"
          :title="assembly.saveState === 'conflict' || assembly.saveState === 'error' ? '组卷篮未保存' : undefined" :description="assembly.message" />
        <div v-if="assembly.selectedQuestionCount || rules" class="assembly-basket__sum">
          <p class="assembly-basket__line"><b>{{ assembly.selectedQuestionCount }}<template v-if="summary.limit"> / {{ summary.limit }}</template> 题</b><template v-if="assembly.missingQuestionIds.length"> · 可用 {{ assembly.orderedQuestions.length }} 题</template> · 约 {{ minutes }} 分钟<template v-if="context === 'class' && total"> · 覆盖失分题 {{ covered ?? 0 }}/{{ total }}</template></p>
          <p class="assembly-basket__comp">选 {{ counts.choice }} · 填 {{ counts.fill }} · 解 {{ counts.essay }}<template v-if="rules">/{{ rules.max_written_questions }}</template> · 难度 {{ difficultyText }}</p>
          <button
            v-if="rules"
            type="button"
            class="assembly-basket__rules"
            :class="unmetRules ? 'is-warning' : 'is-ok'"
            title="查看出卷设置"
            @click="openRules"
          >{{ unmetRules ? `有 ${unmetRules} 条未满足` : '查看班级规则' }}</button>
        </div>
        <StatePanel v-if="!assembly.selectedQuestionCount" kind="empty" title="组卷篮为空"
          description="在题卡上点“加入组卷篮”，也可以先勾选多道题再一起加入。" />
        <StatePanel v-else-if="assembly.questionsState === 'error'" compact kind="error" title="题目暂时无法读取" retry-label="重试" @retry="assembly.loadQuestions(true)" />
        <StatePanel v-else-if="assembly.questionsState === 'loading' && !assembly.orderedQuestions.length" compact kind="loading" title="正在读取题目…" />
        <AssemblyPaperSheet v-else :swap="context === 'class'" @replace="replaceQuestion" />
      </template>
    </div>
    <footer v-if="assembly.loadState === 'ready' || assembly.loadState === 'empty'" class="assembly-basket__foot">
      <AppButton variant="ghost" @click="emit('update:open', false)">继续选题</AppButton>
      <AppButton v-if="assembly.selectedQuestionCount" variant="ghost" class="is-danger" :disabled="assembly.saveState === 'saving'" @click="clear">清空</AppButton>
      <AppButton v-if="context === 'class'" variant="secondary" @click="openRules">班级出卷设置</AppButton>
      <AppButton
        v-if="context === 'class'"
        variant="primary"
        @click="proceed"
      >去组卷篮排版 →</AppButton>
      <AppButton
        v-else
        variant="primary"
        :to="{ path: '/question-assembly', query: { mode: 'edit' } }"
        :as="RouterLink"
        @click="emit('update:open', false)"
      >去组卷篮排版 →</AppButton>
    </footer>
  </Teleport>
</template>
