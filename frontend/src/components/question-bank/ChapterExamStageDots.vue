<script setup lang="ts">
import { computed } from 'vue'
import type { ChapterExamStage } from '../../api/question-bank'

const props = defineProps<{
  stages: readonly ChapterExamStage[]
  source?: boolean
}>()

const stageNames = { midterm: '期中', final: '期末' } satisfies Record<ChapterExamStage, string>
const label = computed(() => {
  const names = props.stages.map(stage => stageNames[stage]).join('、')
  return props.source ? `试卷来源 ${names}` : `本节考到 ${names}`
})
</script>

<template>
  <span v-if="stages.length" class="cep-stage-dots" role="img" :aria-label="label" :title="label">
    <span v-for="stage in stages" :key="stage" class="cep-stage-dot" :class="`is-${stage}`" aria-hidden="true" />
  </span>
</template>
