<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watchPostEffect } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { stepCaption, stepNote, type AnswerMark, type StepEvidenceBox, type StepMark } from './step-marks'
import { useStepFocus } from './step-focus'
import StepMarkDetail from './StepMarkDetail.vue'

const props = withDefaults(defineProps<{
  marks: StepMark[]
  answers?: AnswerMark[]
  scale?: number
  rotation?: number
}>(), { scale: 1, rotation: 0 })
const emit = defineEmits<{ activate: [key: string] }>()
const { active, pinned, rail, select, hover, reset } = useStepFocus()
function activate(key: string) {
  select(key)
  if (pinned.value) emit('activate', key)
}
const layer = ref<HTMLElement>()
const width = ref(0)
const height = ref(0)
function measureLayer() {
  width.value = layer.value?.clientWidth ?? 0
  height.value = layer.value?.clientHeight ?? 0
}
// 图下标签会改变整张卡片高度，避免在尺寸观察回调里再次触发布局。
let resizeFrame = 0
onMounted(measureLayer)
useResizeObserver(layer, () => {
  cancelAnimationFrame(resizeFrame)
  resizeFrame = requestAnimationFrame(measureLayer)
})
onBeforeUnmount(() => { if (resizeFrame) cancelAnimationFrame(resizeFrame) })
const buttons = ref<HTMLButtonElement[]>([])
type Label = { key: string; tone: AnswerMark['tone']; caption: string; detail: string }
type Frame = { box: StepEvidenceBox; labels: Label[] }

// 同一处笔迹合并外框，保留每步独立的批注和交互。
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
  const groups: Frame[] = []
  for (const step of props.marks) {
    if (!step.box) continue
    const group: Frame = { box: step.box, labels: [{
      key: step.key, tone: step.tone, caption: stepCaption(step),
      detail: step.tone === 'success' ? '' : stepNote(step),
    }] }
    for (let i = groups.length - 1; i >= 0; i--) {
      const previous = groups[i]!
      if (!sameWriting(previous.box, group.box)) continue
      group.box = combine(previous.box, group.box)
      group.labels.unshift(...previous.labels)
      groups.splice(i, 1)
    }
    groups.push(group)
  }
  const answers = props.answers ?? []
  for (const [i, mark] of answers.entries()) {
    if (mark.tone === 'neutral' || mark.kind === 'question') continue
    if (mark.kind === 'area' && answers.some(a => a.kind === 'ink' && a.box.page === mark.box.page && a.prefix === mark.prefix)) continue
    if (groups.some(group => sameWriting(group.box, mark.box))) continue
    groups.push({ box: mark.box, labels: [{
      key: 'answer-' + i, tone: mark.tone, caption: (mark.prefix ?? '') + mark.label,
      detail: mark.tone === 'danger' || mark.tone === 'warning' ? mark.detail || mark.label : '',
    }] })
  }
  return groups.map(({ box, labels }) => {
    const first = labels.find(l => l.tone === 'danger') ?? labels.find(l => l.tone === 'warning') ?? labels[0]!
    return { box, labels, first, title: labels.map(l => l.caption).join('；') }
  })
})

const frameStyle = (box: StepEvidenceBox) => ({
  left: box.x * 100 + '%', top: box.y * 100 + '%', width: box.w * 100 + '%', height: box.h * 100 + '%',
  borderWidth: 1.5 / props.scale + 'px',
})
const selected = (frame: Frame) => frame.labels.find(l => l.key === active.value)

// 笔迹跟着原图旋转、缩放，标签始终按屏幕像素排版，保持正向可读。
const sideways = computed(() => props.rotation % 180 !== 0)
const w = computed(() => (sideways.value ? height.value : width.value) * props.scale)
const h = computed(() => (sideways.value ? width.value : height.value) * props.scale)
function screenRect(box: StepEvidenceBox) {
  let { x, y, w: rw, h: rh } = box
  for (let angle = props.rotation; angle > 0; angle -= 90) {
    ;[x, y, rw, rh] = [1 - y - rh, x, rh, rw]
  }
  return { x: x * w.value, y: y * h.value, w: rw * w.value, h: rh * h.value }
}
const labels = computed(() => frames.value.flatMap(frame => frame.labels.map(label => ({ ...label, box: frame.box }))))
const sizes = ref(new Map<string, { w: number; h: number }>())
watchPostEffect(() => {
  // 取实际字体宽度，含小数分、公式和小问前缀。
  const elements = new Map(buttons.value.map(el => [el.dataset.label, el]))
  sizes.value = new Map(labels.value.map(({ key }) => {
    const el = elements.get(key)
    return [key, { w: el?.offsetWidth ?? 0, h: el?.offsetHeight ?? 0 }]
  }))
})

const positions = computed(() => {
  const occupied = frames.value.map(frame => screenRect(frame.box))
  const result = new Map<string, { left: string; top: string; side: string }>()
  for (const label of labels.value) {
    const size = sizes.value.get(label.key)
    if (!size?.w || !size.h) continue
    const box = screenRect(label.box)
    const middle = box.y + (box.h - size.h) / 2
    const x = Math.max(2, Math.min(box.x, w.value - size.w - 2))
    const candidates = [
      { x: box.x + box.w + 9, y: middle, side: 'right' },
      { x: box.x - size.w - 9, y: middle, side: 'left' },
      { x, y: box.y - size.h - 5, side: 'above' },
      { x, y: box.y + box.h + 5, side: 'below' },
    ]
    const pos = candidates.find(p => p.x >= 1 && p.y >= 1 && p.x + size.w < w.value && p.y + size.h < h.value
      && !occupied.some(r => p.x < r.x + r.w + 2 && p.x + size.w + 2 > r.x
        && p.y < r.y + r.h + 2 && p.y + size.h + 2 > r.y))
    if (!pos) continue // 四边都放不下时移到图下的批注栏。
    occupied.push({ ...size, ...pos })
    result.set(label.key, { left: pos.x + 'px', top: pos.y + 'px', side: pos.side })
  }
  return result
})
const detail = computed(() => {
  const label = labels.value.find(l => l.key === active.value && l.detail)
  const anchor = label && buttons.value.find(el => el.dataset.label === label.key)
  return label && anchor ? { anchor, text: label.detail } : null
})
</script>

<template>
  <div ref="layer" class="smp-layer" @keydown.esc.stop="reset">
    <button v-for="frame in frames" :key="frame.first.key" type="button"
      class="grading-mark smp-box" :class="{ 'is-active': selected(frame), 'is-dim': active && !selected(frame) }"
      :style="frameStyle(frame.box)" :data-tone="selected(frame)?.tone ?? frame.first.tone"
      :aria-label="frame.title" :aria-pressed="!!selected(frame) && pinned"
      @click.stop="activate(selected(frame)?.key ?? frame.first.key)"
      @mouseenter="hover(frame.first.key)" @mouseleave="hover(null)"
      @focus="hover(frame.first.key)" @blur="hover(null)"
    />
    <div class="smp-labels" :style="{
      width: w + 'px', height: h + 'px',
      transform: `translate(-50%, -50%) scale(${1 / scale}) rotate(${-rotation}deg)`,
    }">
      <Teleport v-for="label in labels" :key="label.key" :to="rail ?? 'body'" :disabled="!rail || positions.has(label.key)">
        <button ref="buttons" type="button" class="smp-tag"
          :class="{ 'is-active': active === label.key, 'is-inline': positions.has(label.key) }"
          :style="{ left: positions.get(label.key)?.left, top: positions.get(label.key)?.top }"
          :data-side="positions.get(label.key)?.side" :data-tone="label.tone" :data-label="label.key"
          :aria-pressed="active === label.key && pinned" :aria-label="label.caption"
          @mouseenter="hover(label.key)" @mouseleave="hover(null)"
          @focus="hover(label.key)" @blur="hover(null)" @keydown.esc.stop="reset"
          @click.stop="activate(label.key)"
        ><span>{{ label.caption }}</span></button>
      </Teleport>
    </div>
    <StepMarkDetail v-if="detail" :anchor="detail.anchor" :text="detail.text" :pinned="pinned" />
  </div>
</template>

<style scoped>
.smp-layer { position: absolute; inset: 0; pointer-events: none; }
.smp-labels { position: absolute; top: 50%; left: 50%; pointer-events: none; }
.smp-box, .smp-tag { --mark-ink: var(--color-danger-ink); pointer-events: auto; cursor: pointer; }
[data-tone="success"] { --mark-ink: var(--color-success-ink); }
[data-tone="warning"] { --mark-ink: var(--color-warning-active); }
[data-tone="blank"] { --mark-ink: var(--color-text-secondary); }
.smp-box[data-tone="blank"] { border-style: dashed; }
.smp-box.is-dim { opacity: .45; }
.smp-box.is-active { outline: 1px solid var(--mark-ink); background: color-mix(in srgb, var(--mark-ink) 4%, transparent); }
.smp-tag {
  display: block;
  box-sizing: border-box;
  width: max-content;
  max-width: 13em;
  min-width: 0;
  min-height: 0;
  padding: 3px 6px;
  border: 1px solid color-mix(in srgb, var(--mark-ink) 32%, white);
  border-radius: 5px;
  background: color-mix(in srgb, var(--mark-ink) 5%, white);
  color: var(--mark-ink);
  font: 600 13px/1.35 system-ui, sans-serif;
  text-align: left;
  white-space: nowrap;
}
.smp-tag[data-tone="warning"] { color: var(--color-warning); background: var(--color-warning-subtle); }
.smp-tag span { display: block; text-overflow: ellipsis; overflow: hidden; }
.smp-tag.is-inline { position: absolute; }
.smp-tag.is-active { border-color: currentColor; box-shadow: 0 0 0 1px currentColor; }
.smp-tag:is([data-side="right"], [data-side="left"])::before {
  content: "";
  position: absolute;
  top: 50%;
  width: 9px;
  height: 1px;
  background: var(--mark-ink);
  opacity: .65;
}
.smp-tag[data-side="right"]::before { right: 100%; }
.smp-tag[data-side="left"]::before { left: 100%; }
</style>
