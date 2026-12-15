<script setup lang="ts">
import { computed } from 'vue'
import { formatScore } from '../../lib/format'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { stepLabel, stepNote, type StepMark } from './step-marks'

const props = defineProps<{ marks: StepMark[]; scores?: boolean }>()
const issues = computed(() => props.marks.filter(mark => mark.tone !== 'success'))
</script>

<template>
  <ul v-if="issues.length" class="grading-notes" aria-label="失分与待核步骤">
    <li v-for="mark in issues" :key="mark.key" class="grading-note" :data-tone="mark.tone">
      <strong>
        {{ stepLabel(mark) }}
        <span v-if="mark.tone === 'warning'">待核</span>
        <span v-else-if="scores && mark.maxScore > 0">{{ formatScore(mark.displayScore) }} / {{ formatScore(mark.maxScore) }} 分</span>
      </strong>
      <span>
        <QuestionHtmlBlock :text="stepNote(mark)" inline wrap typeset-text />
        <small v-if="mark.teacherOverride">教师给分</small>
        <small v-if="!mark.box">未定位笔迹</small>
      </span>
      <slot :mark="mark" />
    </li>
  </ul>
</template>

<style scoped>
.grading-notes { font-size: var(--font-size-dense); }
.grading-note strong { display: inline-flex; gap: .35em; }
.grading-note small { margin-left: .4em; color: var(--muted-foreground); white-space: nowrap; }
</style>
