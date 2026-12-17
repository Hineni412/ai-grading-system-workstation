<script setup lang="ts">
import { computed } from 'vue'
import { formatScore } from '../../lib/format'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { stepLabel, stepNote, type StepMark } from './step-marks'
import { useStepFocus } from './step-focus'

const props = defineProps<{ marks: StepMark[]; scores?: boolean }>()
const issues = computed(() => props.marks.filter(mark => mark.tone !== 'success'))
const { active, pinned, hover, select, reset } = useStepFocus()
</script>

<template>
  <ul v-if="issues.length" class="grading-notes" aria-label="失分与待核步骤">
    <li v-for="mark in issues" :key="mark.key">
      <component :is="mark.box ? 'button' : 'div'" :type="mark.box ? 'button' : undefined"
        class="grading-note" :data-tone="mark.tone" :class="{ 'is-active': mark.key === active }"
        :aria-pressed="mark.box ? pinned && active === mark.key : undefined"
        @mouseenter="mark.box && hover(mark.key)" @mouseleave="hover(null)"
        @focus="hover(mark.key)" @blur="hover(null)" @keydown.esc.stop="reset"
        @click.stop="mark.box && select(mark.key)">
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
      </component>
    </li>
  </ul>
</template>

<style scoped>
.grading-notes { font-size: var(--font-size-dense); }
.grading-note {
  width: 100%;
  text-align: start;
  padding: 3px 5px;
  font-size: inherit;
  background: transparent;
  color: inherit;
  border: 0;
  border-radius: var(--radius-control);
}
button.grading-note { cursor: pointer; }
button.grading-note:hover, .grading-note.is-active {
  background: color-mix(in srgb, var(--mark-ink) 7%, transparent);
  box-shadow: inset 3px 0 0 var(--mark-ink);
}
.grading-note strong { display: inline-flex; gap: .35em; }
.grading-note small { margin-left: .4em; color: var(--muted-foreground); white-space: nowrap; }
</style>
