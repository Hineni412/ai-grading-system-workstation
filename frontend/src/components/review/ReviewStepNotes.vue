<script setup lang="ts">
import { computed } from 'vue'
import { formatScore } from '../../lib/format'
import { batchStepNotes } from './batch-step-notes'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { stepLabel, type StepMark } from '../results-center/step-marks'
import { useStepFocus } from '../results-center/step-focus'

const props = defineProps<{ marks: StepMark[] }>()
const issues = computed(() => batchStepNotes(props.marks))
const { active, pinned, hover, select, reset } = useStepFocus()
</script>

<template>
  <ul class="proof-notes" aria-label="按原因归并的失分与待核步骤">
    <li v-for="issue in issues" :key="issue.marks[0]!.key" class="grading-note" :data-tone="issue.tone">
      <span class="reason">
        <strong>{{ issue.tone === 'warning' ? '待核' : '失分' }}</strong>
        <QuestionHtmlBlock :text="issue.text" inline wrap typeset-text />
        <small v-if="issue.teacher">教师给分</small>
      </span>
      <button v-for="mark in issue.marks" :key="mark.key" type="button"
        :class="{ linked: mark.key === active }"
        :title="mark.box ? '定位笔迹 · ' + mark.goal : '原卷没有可靠位置，关联评分步骤'"
        @keydown.enter.stop @keydown.space.stop :aria-pressed="pinned && active === mark.key" @mouseenter="hover(mark.key)"
        @mouseleave="hover(null)" @focus="hover(mark.key)" @blur="hover(null)"
        @keydown.esc.stop="reset" @click.stop="select(mark.key)">
        {{ stepLabel(mark) }} {{ formatScore(mark.displayScore) }}/{{ formatScore(mark.maxScore) }}
        <small>{{ mark.box ? '定位' : '未定位' }}</small>
      </button>
    </li>
  </ul>
</template>

<style scoped>
.proof-notes {display:grid;gap:5px;font-size:var(--font-size-dense);line-height:20px}
.proof-notes .grading-note {display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:2px 0}
.reason {display:inline-flex;align-items:baseline;gap:6px;margin-right:auto;color:var(--color-text-primary)}
.reason strong {padding:1px 6px;white-space:nowrap;color:var(--color-danger);background:var(--color-danger-subtle);border-radius:5px}
[data-tone=warning] .reason strong {color:var(--color-warning);background:var(--color-warning-subtle)}
button {border:1px solid var(--color-border-default);background:var(--color-bg-subtle);color:var(--color-ai);border-radius:6px;padding:2px 7px;font-variant-numeric:tabular-nums;cursor:pointer}
button.linked,button:hover {color:white;background:var(--color-ai)}
small {font-size:var(--font-size-caption);opacity:.9}
</style>
