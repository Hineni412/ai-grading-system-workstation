<script setup lang="ts">
import { computed, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'

import { useAssemblyStore } from '../../stores/assembly'
import { validPaperQuestionCount } from '../../api/paper-rules'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AssemblyPaperSheet from '../question-assembly/AssemblyPaperSheet.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import '../../styles/question-assembly.css'

const props = defineProps<{ open: boolean; context: 'class' | 'bank'; covered?: number; total?: number }>()
const emit = defineEmits<{ 'update:open': [open: boolean]; replace: [id: number]; proceed: [] }>()

const assembly = useAssemblyStore()
const router = useRouter()
const { confirm } = useConfirm()

const rules = computed(() => (
  typeof assembly.draft.practice_rules === 'object' && assembly.draft.practice_rules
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

let returnFocus: HTMLElement | null = null
watch(() => props.open, (open) => {
  if (!open) return
  returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  if (assembly.loadState === 'idle') void assembly.load()
}, { immediate: true, flush: 'sync' })

function restoreFocus(event: Event): void {
  event.preventDefault()
  const target = returnFocus?.isConnected ? returnFocus : document.querySelector<HTMLElement>(
    props.context === 'bank' ? '.qb-basket-tray button' : '.class-assembly .basket-handle',
  )
  target?.focus({ preventScroll: true })
}

const handleCount = computed(() => (
  rules.value
    ? `${assembly.selectedQuestionCount}/${rules.value.question_count}`
    : `${assembly.selectedQuestionCount} 题`
))

function openRules(): void {
  emit('update:open', false)
  void router.push({ path: '/question-assembly', query: { mode: 'edit', rules: '1' } })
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
    title: `清空试卷篮中的 ${assembly.selectedQuestionCount} 道题？`,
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
  })
}
</script>

<template>
  <button
    v-if="!open"
    type="button"
    class="basket-handle"
    :aria-label="`展开试卷篮（${handleCount}）`"
    title="展开试卷篮（B 键）"
    @click="emit('update:open', true)"
  ><span class="basket-handle__label">试卷篮</span><span :key="handleCount" class="basket-handle__count fx-enter">{{ handleCount }}</span></button>
  <Sheet :open="open" @update:open="emit('update:open', $event)">
  <SheetContent class="assembly-basket" :aria-describedby="undefined" @close-auto-focus="restoreFocus">
    <SheetHeader class="assembly-basket__head">
      <SheetTitle as="h2">试卷篮</SheetTitle>
      <span class="assembly-basket__title" :title="assembly.draft.title">{{ assembly.draft.title || '未命名试卷' }}</span>
    </SheetHeader>
    <div class="assembly-basket__scroll">
      <StatePanel v-if="assembly.loadState === 'loading'" compact kind="loading" title="正在读取试卷篮…" />
      <StatePanel v-else-if="assembly.loadState === 'error'" compact kind="error" title="试卷篮暂时无法读取" retry-label="重试" @retry="assembly.load()" />
      <template v-else>
      <p v-if="assembly.saveState === 'saving'" role="status" class="assembly-basket__note">正在保存试卷篮…</p>
      <FeedbackBanner v-else-if="assembly.message" tone="warning" :title="assembly.saveState === 'conflict' || assembly.saveState === 'error' ? '试卷篮未保存' : undefined" :description="assembly.message" />
      <div v-if="assembly.selectedQuestionCount || rules" class="assembly-basket__sum">
        <p class="assembly-basket__line"><b>{{ assembly.selectedQuestionCount }} 题</b><template v-if="assembly.missingQuestionIds.length"> · 可用 {{ assembly.orderedQuestions.length }} 题</template> · 约 {{ minutes }} 分钟<template v-if="context === 'class' && total"> · 覆盖失分题 {{ covered ?? 0 }}/{{ total }}</template></p>
        <p class="assembly-basket__comp">选 {{ counts.choice }} · 填 {{ counts.fill }} · 解 {{ counts.essay }}<template v-if="rules">/{{ rules.max_written_questions }}</template> · 难度 {{ difficultyText }}</p>
        <button
          v-if="rules"
          type="button"
          class="assembly-basket__rules"
          :class="unmetRules ? 'is-warning' : 'is-ok'"
          title="查看出卷设置"
          @click="openRules"
        >{{ unmetRules ? `有 ${unmetRules} 条未满足` : '规则全部满足 ✓' }}</button>
      </div>
      <StatePanel v-if="!assembly.selectedQuestionCount" kind="empty" title="试卷篮为空"
        description="在题卡上点“加入试卷篮”，也可以先勾选多道题再一起加入。">
        <template #actions><AppButton variant="secondary" @click="emit('update:open', false)">返回选题</AppButton></template>
      </StatePanel>
      <StatePanel v-else-if="assembly.questionsState === 'error'" compact kind="error" title="题目暂时无法读取" retry-label="重试" @retry="assembly.loadQuestions(true)" />
      <StatePanel v-else-if="assembly.questionsState === 'loading' && !assembly.orderedQuestions.length" compact kind="loading" title="正在读取题目…" />
      <AssemblyPaperSheet v-else variant="drawer" :swap="context === 'class'" @replace="replaceQuestion" />
      </template>
    </div>
    <footer v-if="assembly.loadState === 'ready' || assembly.loadState === 'empty'" class="assembly-basket__foot">
      <AppButton
        v-if="context === 'class'"
        variant="primary"
        @click="proceed"
      >去整理与出卷 →</AppButton>
      <AppButton
        v-else
        variant="primary"
        :to="{ path: '/question-assembly', query: { mode: 'edit' } }"
        :as="RouterLink"
        @click="emit('update:open', false)"
      >去整理与出卷 →</AppButton>
      <AppButton v-if="assembly.selectedQuestionCount" variant="ghost" class="is-danger" :disabled="assembly.saveState === 'saving'" @click="clear">清空</AppButton>
    </footer>
  </SheetContent>
  </Sheet>
</template>
