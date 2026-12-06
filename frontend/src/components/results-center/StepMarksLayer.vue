<script setup lang="ts">
import { computed, ref } from 'vue'
import { useResizeObserver } from '@vueuse/core'

import { formatScore } from '../../lib/format'
import { circledStep, sameEvidenceBox, type AnswerMark, type StepMark } from './step-marks'

const props = withDefaults(defineProps<{
  marks: StepMark[]
  answers?: AnswerMark[]
  unlocated?: StepMark[]
  activeKey?: string | null
  interactive?: boolean
}>(), {
  unlocated: () => [],
  answers: () => [],
  activeKey: null,
  interactive: false,
})

const emit = defineEmits<{
  hover: [key: string | null]
  select: [key: string]
}>()

interface RectPx { x: number; y: number; w: number; h: number }

const layerEl = ref<HTMLElement | null>(null)
const imgSize = ref({ w: 0, h: 0 })
useResizeObserver(layerEl, () => {
  const el = layerEl.value
  if (el) imgSize.value = { w: el.offsetWidth, h: el.offsetHeight }
})

const CHIP_H = 22
const BADGE = 20
const FRAME_GAP = 5

const overlap = (a: RectPx, b: RectPx) =>
  a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y

function shortNote(mark: StepMark): string {
  if (mark.brief) return mark.brief
  const text = mark.fullText.replace(/\s+/gu, ' ').trim()
  return text.length <= 12 ? text : ''
}

function chipText(mark: StepMark): string {
  if (mark.teacherOverride || mark.tone === 'success') return `${formatScore(mark.displayScore)}分`
  if (mark.carriedFrom !== null) return `沿用${circledStep(mark.carriedFrom)}`
  const note = shortNote(mark)
  if (mark.tone === 'warning') return note ? `待核 ${note}` : '待核'
  return note || '失分'
}

function markTitle(mark: StepMark): string {
  return [mark.labelPrefix, `第 ${mark.index} 步`, mark.teacherOverride ? '教师' : '',
    mark.fullText || mark.brief || mark.goal || chipText(mark)].filter(Boolean).join(' ')
}

// 估算批注条宽度（px）：去掉 latex 记号按字符宽估，封顶 240。
function estimateChipWidth(text: string): number {
  const latexGroups = (text.match(/\$[^$]*\$/g) ?? []).length
  const plain = text.replace(/\$([^$]*)\$/g, (_m, g: string) => g.replace(/\\[a-zA-Z]+|[{}]/g, ''))
  let width = 14 + latexGroups * 20
  for (const ch of plain) width += /[ -~]/.test(ch) ? 7 : 13
  return Math.min(Math.max(width, 30), 240)
}

const pxStyle = (r: RectPx) => ({
  left: `${r.x}px`, top: `${r.y}px`, width: `${r.w}px`, height: `${r.h}px`,
})

const placed = computed(() => {
  const { w: width, h: height } = imgSize.value
  if (width <= 0 || height <= 0) return { steps: [], answers: [] }
  const toPx = (box: RectPx): RectPx => ({
    x: box.x * width, y: box.y * height, w: box.w * width, h: box.h * height,
  })
  const steps = props.marks.flatMap(mark => mark.box ? [{ mark, box: toPx(mark.box) }] : [])
  const answers = props.answers
    .filter(mark => mark.kind !== 'ink' || !props.marks.some(step => step.box && sameEvidenceBox(mark.box, step.box)))
    .map(mark => ({ mark, box: toPx(mark.box) }))
  const taken = [...steps, ...answers].map(({ box }) => ({
    x: box.x - FRAME_GAP, y: box.y - FRAME_GAP, w: box.w + 2 * FRAME_GAP, h: box.h + 2 * FRAME_GAP,
  }))

  function placeLabel(box: RectPx, w: number, h: number): RectPx | undefined {
    if (w > width || h > height) return undefined
    const gap = FRAME_GAP + 3
    const top = Math.min(box.y, height - h)
    const left = Math.min(box.x, width - w)
    const right = Math.max(0, Math.min(box.x + box.w - w, width - w))
    const above = box.y - gap - h
    const below = box.y + box.h + gap
    const spots = [
      { x: box.x + box.w + gap, y: top, w, h },
      { x: box.x - gap - w, y: top, w, h },
      { x: left, y: above, w, h },
      { x: right, y: above, w, h },
      { x: left, y: below, w, h },
      { x: right, y: below, w, h },
    ]
    const spot = spots.find(r => r.x >= 0 && r.y >= 0 && r.x + w <= width && r.y + h <= height
      && !taken.some(other => overlap(r, other)))
    if (spot) taken.push(spot)
    return spot
  }

  const labels = new Set<string>()
  return {
    steps: steps.map(step => {
      const { mark, box } = step
      const text = [mark.labelPrefix, chipText(mark)].filter(Boolean).join(' ')
      const chip = placeLabel(box, estimateChipWidth(text) + BADGE + (mark.teacherOverride ? 32 : 0), CHIP_H)
      return { ...step, label: chip ?? placeLabel(box, BADGE, BADGE), text: chip ? text : '' }
    }),
    answers: answers.map(answer => {
      const { mark, box } = answer
      const label = labels.has(mark.label) ? undefined : placeLabel(box, estimateChipWidth(mark.label), CHIP_H)
      if (label) labels.add(mark.label)
      return { ...answer, label }
    }),
  }
})

const isActive = (key: string) => props.activeKey === key
const onSelect = (key: string) => {
  if (props.interactive) emit('select', key)
}
const onHover = (key: string | null) => {
  if (props.interactive) emit('hover', key)
}
</script>

<template>
  <div ref="layerEl" class="smp-layer" :style="{ '--smp-frame-gap': `${FRAME_GAP}px` }">
    <template v-for="(answer, index) in placed.answers" :key="index">
      <div class="smp-answer-box" :data-kind="answer.mark.kind" :data-tone="answer.mark.tone" :style="pxStyle(answer.box)" role="img" :aria-label="answer.mark.label" />
      <span v-if="answer.label" class="smp-answer-label" :data-tone="answer.mark.tone" :style="pxStyle(answer.label)" aria-hidden="true">{{ answer.mark.label }}</span>
    </template>
    <template v-for="p in placed.steps" :key="p.mark.key">
      <button
        type="button"
        class="smp-box"
        :class="[`is-${p.mark.tone}`, {
          'is-active': isActive(p.mark.key),
          'is-faded': activeKey !== null && activeKey !== undefined && !isActive(p.mark.key),
        }]"
        :style="pxStyle(p.box)"
        :title="markTitle(p.mark)"
        :aria-label="markTitle(p.mark)"
        :tabindex="interactive ? 0 : -1"
        @click.stop="onSelect(p.mark.key)"
        @mouseenter="onHover(p.mark.key)"
        @mouseleave="onHover(null)"
      />
      <button
        v-if="p.label"
        type="button"
        class="smp-label"
        :class="[`is-${p.mark.tone}`, { 'smp-label--number': !p.text }]"
        :style="pxStyle(p.label)"
        :title="markTitle(p.mark)"
        :aria-label="markTitle(p.mark)"
        :tabindex="interactive ? 0 : -1"
        @click.stop="onSelect(p.mark.key)"
        @mouseenter="onHover(p.mark.key)"
        @mouseleave="onHover(null)"
      >
        <span class="smp-label__number">{{ p.text ? circledStep(p.mark.index) : p.mark.index }}</span>
        <span v-if="p.text" class="smp-label__text">{{ p.text }}</span>
        <i v-if="p.text && p.mark.teacherOverride" class="smp-tag">教师</i>
      </button>
    </template>
    <div v-if="unlocated.length" class="smp-unlocated">
      未定位笔迹
      <button
        v-for="mark in unlocated"
        :key="mark.key"
        type="button"
        class="smp-badge smp-badge--inline"
        :class="[`is-${mark.tone}`, { 'smp-badge--part': mark.labelPrefix }]"
        :title="markTitle(mark)"
        :aria-label="`第 ${mark.index} 步未定位笔迹`"
        :tabindex="interactive ? 0 : -1"
        @click.stop="onSelect(mark.key)"
        @mouseenter="onHover(mark.key)"
        @mouseleave="onHover(null)"
      >{{ mark.labelPrefix }}{{ mark.index }}</button>
    </div>
  </div>
</template>

<style scoped>
.smp-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.smp-answer-box,
.smp-answer-label {
  --answer-mark-color: var(--primary);
  position: absolute;
  box-sizing: border-box;
}
.smp-box::before,
.smp-answer-box::before {
  position: absolute;
  inset: calc(-1 * var(--smp-frame-gap));
  border: 1px solid var(--answer-mark-color);
  border-radius: 4px;
  content: '';
  pointer-events: none;
}
.smp-answer-box[data-kind='area']::before, .smp-answer-box[data-kind='question']::before { border-style: dashed; }
.smp-answer-box[data-tone='success'], .smp-answer-label[data-tone='success'] { --answer-mark-color: var(--color-success); }
.smp-answer-box[data-tone='danger'], .smp-answer-label[data-tone='danger'] { --answer-mark-color: var(--color-danger); }
.smp-answer-box[data-tone='warning'], .smp-answer-label[data-tone='warning'] { --answer-mark-color: var(--color-warning); }
.smp-answer-label {
  padding: 0 6px;
  overflow: hidden;
  border: 1px solid var(--answer-mark-color);
  border-radius: 4px;
  background: var(--card);
  color: var(--color-text-primary);
  font-size: var(--font-size-caption);
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.smp-box,
.smp-label {
  min-height: 0;
}
.smp-box {
  position: absolute;
  box-sizing: border-box;
  display: block;
  padding: 0;
  border: 0;
  background: transparent;
  pointer-events: auto;
  cursor: default;
}
.smp-box.is-success { --answer-mark-color: var(--color-success); }
.smp-box.is-danger { --answer-mark-color: var(--color-danger); }
.smp-box.is-warning { --answer-mark-color: var(--color-warning); }
.smp-box.is-warning::before { border-style: dashed; }
.smp-box.is-active { z-index: 2; }
.smp-box.is-active::before { border-width: 2px; }
.smp-box:focus-visible { outline-offset: var(--smp-frame-gap); }
.smp-box.is-faded { opacity: 0.28; }
.smp-badge {
  position: absolute;
  display: grid;
  width: 20px;
  height: 20px;
  place-items: center;
  border-radius: 50%;
  color: var(--card);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
}
.smp-badge.is-success { background: var(--color-success); }
.smp-badge.is-danger { background: var(--color-danger); }
.smp-badge.is-warning { background: var(--color-warning); }
.smp-badge--inline {
  position: static;
  display: inline-grid;
}
.smp-badge--part {
  width: auto;
  padding-inline: 4px;
  border-radius: 4px;
}
.smp-label {
  position: absolute;
  z-index: 3;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0 5px;
  border: 1px solid;
  border-radius: 4px;
  overflow: hidden;
  font-size: var(--font-size-caption);
  line-height: 1;
  text-align: start;
  white-space: nowrap;
  pointer-events: auto;
  cursor: default;
}
.smp-label--number { justify-content: center; padding: 0; border-radius: 50%; }
.smp-label__number { font-weight: var(--font-weight-semibold); flex: none; }
.smp-label__text { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.smp-label.is-success {
  border-color: var(--color-success);
  background: color-mix(in srgb, var(--color-success) 88%, black);
  color: var(--card);
}
.smp-label.is-danger {
  border-color: var(--color-danger);
  background: color-mix(in srgb, var(--color-danger) 12%, var(--card));
  color: var(--color-danger);
}
.smp-label.is-warning {
  border-style: dashed;
  border-color: var(--color-warning);
  background: color-mix(in srgb, var(--color-warning) 14%, var(--card));
  color: var(--color-text-primary);
}
.smp-tag {
  display: inline-block;
  padding: 0 4px;
  border-radius: 3px;
  font-size: var(--font-size-caption);
  font-style: normal;
  font-weight: var(--font-weight-medium);
  flex: none;
  background: var(--primary);
  color: var(--card);
}
.smp-unlocated {
  position: absolute;
  bottom: 2px;
  left: 6px;
  z-index: 3;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  max-width: calc(100% - 12px);
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--card);
  color: var(--color-text-primary);
  box-shadow: 0 0 0 1px var(--border);
  font-size: var(--font-size-caption);
}
.smp-unlocated .smp-badge { pointer-events: auto; }
</style>
