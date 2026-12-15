<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { classAnalysisApi, type ClassQuestionPreview } from '../../api/class-analysis'
import type { ConfigSource, ConfigAmbiguousAssetDecision } from '../../api/config-workspace'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { configSourceAssets, configAssetPlacement, configQuestionPreviewContent } from './config-question-materials'

const props = defineProps<{
  sessionId: number
  questionId: string
  source: ConfigSource | null
  decisions: ConfigAmbiguousAssetDecision[]
}>()
const emit = defineEmits<{ close: []; review: [questionId: string] }>()
const question = computed(() => props.source?.questions.find(q => q.question_id === props.questionId))
const preview = ref<ClassQuestionPreview>()
const failed = ref(false)
const attempt = ref(0)
const roles = ['question', 'answer'] as const

// 仅在本场来源和赋分版本一致时使用草稿中的题图归属。
function content(kind: typeof roles[number]) {
  const source = props.source
  const item = question.value
  if (!item || !source) return {}
  const urls = configSourceAssets(source).filter(asset => {
    const decision = props.decisions.find(d => d.candidate_id === asset.asset_id)
    const placement = configAssetPlacement(asset, decision)
    return decision?.action !== 'ignore' && placement.questionId === item.question_id && placement.assetKind === kind
  }).map(asset => asset.asset_url)
  const { blocks, supplemental } = configQuestionPreviewContent(item, kind, urls)
  return { blocks, supplementalImageUrls: supplemental, fallback: kind === 'question' ? item.question_preview : item.answer_preview }
}

watch([question, () => props.sessionId, () => props.questionId, attempt], async ([local, id, qid], _, onCleanup) => {
  failed.value = false
  preview.value = undefined
  if (local) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await classAnalysisApi.getQuestionPreview(id, qid, { signal: controller.signal })
    if (!controller.signal.aborted) preview.value = result
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}, { immediate: true })
</script>

<template>
  <AppDialog open :title="`${questionId} · 题面`" @update:open="!$event && emit('close')">
    <template v-if="question">
      <section v-for="kind in roles" :key="kind">
        <h4 v-if="kind === 'answer'">参考答案</h4>
        <QuestionContentRenderer v-bind="content(kind)" :image-alt="kind === 'question' ? '题目配图' : '答案配图'"
          :empty-label="kind === 'question' ? '题面暂不可用' : '本卷未提供参考答案'" />
      </section>
    </template>
    <template v-else-if="preview">
      <p v-if="preview.notice">{{ preview.notice }}</p>
      <QuestionContentRenderer v-if="preview.text || preview.rich_content.question_blocks.length || !preview.notice"
        :blocks="preview.rich_content.question_blocks" :fallback="preview.text" />
    </template>
    <p v-else-if="failed" role="alert">未能读取本题题面。<AppButton size="small" @click="attempt++">重试</AppButton></p>
    <p v-else role="status">正在读取题面…</p>
    <template #footer>
      <AppButton v-if="question" variant="secondary" @click="emit('review', questionId)">回到本题拆题结果</AppButton>
      <AppButton @click="emit('close')">继续赋分</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
h4 { margin-block: var(--space-4) var(--space-2); color: var(--color-accent); }
</style>
