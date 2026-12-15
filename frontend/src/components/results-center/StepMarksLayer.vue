<script setup lang="ts">
import { computed } from 'vue'
import { stepLabel, stepNote, type AnswerMark, type StepEvidenceBox, type StepMark } from './step-marks'

const props = defineProps<{
  marks: StepMark[]
  answers?: AnswerMark[]
  activeKey?: string | null
  interactive?: boolean
}>()
const emit = defineEmits<{ hover: [key: string | null]; select: [key: string] }>()

// 与报告和课堂的 group_annotations 一致。即使两个框大小不同，也合并同一处笔迹。
function sameWriting(a: StepEvidenceBox, b: StepEvidenceBox) {
  if (a.page !== b.page) return false
  const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)
  const h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y)
  return w > 0 && h > 0 && w * h >= .65 * Math.min(a.w * a.h, b.w * b.h)
}

function combine(a: StepEvidenceBox, b: StepEvidenceBox) {
  const x = Math.min(a.x, b.x)
  const y = Math.min(a.y, b.y)
  return { page: a.page, x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y }
}

const frames = computed(() => {
  const groups: { box: StepEvidenceBox; steps: StepMark[] }[] = []
  for (const step of props.marks) {
    if (!step.box || step.tone === 'success') continue
    const group = { box: step.box, steps: [step] }
    for (let i = groups.length - 1; i >= 0; i--) {
      const previous = groups[i]!
      if (!sameWriting(previous.box, group.box)) continue
      group.box = combine(previous.box, group.box)
      group.steps.unshift(...previous.steps)
      groups.splice(i, 1)
    }
    groups.push(group)
  }
  return groups.map(({ box, steps }) => {
    const active = steps.find(step => step.key === props.activeKey)
    return {
      box, steps, active, key: steps[0]!.key,
      tone: steps.some(step => step.tone === 'danger') ? 'danger' : 'warning',
      title: steps.map(step => stepLabel(step) + ' ' + stepNote(step)).join('；'),
    }
  })
})

// 选填题优先用笔迹定位，避免答位和题面再次包围同一个答案。
const answers = computed(() => {
  if (frames.value.length) return []
  const candidates = (props.answers ?? []).filter(mark => mark.tone === 'danger' || mark.tone === 'warning')
  const visible: AnswerMark[] = []
  for (const mark of candidates) {
    if (mark.kind === 'area' && candidates.some(other => other.kind === 'ink' && other.box.page === mark.box.page)) continue
    if (!visible.some(other => sameWriting(other.box, mark.box))) visible.push(mark)
  }
  return visible
})

const frameStyle = (box: StepEvidenceBox) => ({
  left: box.x * 100 + '%', top: box.y * 100 + '%', width: box.w * 100 + '%', height: box.h * 100 + '%',
})
const position = (box: StepEvidenceBox) => ({ 'is-below': box.y < .12 && box.y + box.h < .88, 'is-right': box.x > .55 })
</script>

<template>
  <div class="smp-layer">
    <div v-for="(answer, i) in answers" :key="i" class="grading-mark smp-answer-box"
      :class="position(answer.box)" :style="frameStyle(answer.box)" :data-tone="answer.tone"
      role="img" :aria-label="answer.label">
      <span class="grading-mark__id">{{ answer.tone === 'warning' ? '待核' : '×' }}</span>
    </div>
    <component
      :is="interactive ? 'button' : 'span'"
      v-for="frame in frames"
      :key="frame.key"
      :type="interactive ? 'button' : undefined"
      class="grading-mark smp-box"
      :class="[position(frame.box), { 'is-active': frame.active }]"
      :style="frameStyle(frame.box)"
      :data-tone="frame.tone"
      :title="frame.title"
      :aria-label="frame.title"
      @click.stop="interactive && emit('select', frame.active?.key ?? frame.key)"
      @mouseenter="interactive && emit('hover', frame.active?.key ?? frame.key)"
      @mouseleave="interactive && emit('hover', null)"
    >
      <span class="grading-mark__id">
        <span v-for="step in frame.steps" :key="step.key"
          @mouseenter="interactive && emit('hover', step.key)"
          @click.stop="interactive && emit('select', step.key)">{{ stepLabel(step) }}</span>
      </span>
    </component>
  </div>
</template>

<style scoped>
.smp-layer { position: absolute; inset: 0; pointer-events: none; }
button.smp-box { pointer-events: auto; cursor: pointer; }
.smp-box.is-active { outline: 1px solid var(--mark-ink); z-index: 1; }
</style>
