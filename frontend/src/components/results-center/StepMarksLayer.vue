<script setup lang="ts">
import { computed, ref } from 'vue'
import { useResizeObserver } from '@vueuse/core'

import { formatScore } from '../../lib/format'
import { circledStep, type StepMark } from './step-marks'

// 步骤框图层（D 样式）：框 + 编号徽标 + 短批注，坐标均为本图层框的 0–1 比例。
// mark.box 由调用方映射到本帧坐标；null 表示不在此帧。
const props = withDefaults(defineProps<{
  marks: StepMark[]
  missing?: StepMark[]
  activeKey?: string | null
  interactive?: boolean
}>(), {
  missing: () => [],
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

const overlap = (a: RectPx, b: RectPx) =>
  a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y

// 批注永远一行短字：教师改分只显示分数+教师标；其余用 brief，否则截断完整文案（全文留在 tooltip）。
function shortNote(mark: StepMark): string {
  if (mark.brief) return mark.brief
  const text = mark.fullText.replace(/\s+/g, ' ').trim()
  return text.length > 12 ? `${text.slice(0, 12)}…` : text
}

function chipText(mark: StepMark): string {
  if (mark.teacherOverride || mark.tone === 'success') return `${formatScore(mark.displayScore)}分`
  if (mark.carriedFrom !== null) return `沿用${circledStep(mark.carriedFrom)}`
  if (mark.tone === 'warning') return `待核 ${shortNote(mark)}`
  return shortNote(mark)
}

function markTitle(mark: StepMark): string {
  return [mark.labelPrefix, mark.fullText || mark.goal || chipText(mark)].filter(Boolean).join(' ')
}

// 估算批注条宽度（px）：去掉 latex 记号按字符宽估，封顶 240。
function estimateChipWidth(text: string): number {
  const latexGroups = (text.match(/\$[^$]*\$/g) ?? []).length
  const plain = text.replace(/\$([^$]*)\$/g, (_m, g: string) => g.replace(/\\[a-zA-Z]+|[{}]/g, ''))
  let width = 14 + latexGroups * 20
  for (const ch of plain) width += /[ -~]/.test(ch) ? 7 : 13
  return Math.min(Math.max(width, 30), 240)
}

interface Placed {
  mark: StepMark
  box: RectPx
  badge: RectPx
  chip: RectPx
  text: string
}

const placed = computed<Placed[]>(() => {
  const W = imgSize.value.w
  const H = imgSize.value.h
  if (W <= 0 || H <= 0) return []
  const boxed = props.marks.filter((m) => m.box !== null)
  const toPx = (r: { x: number; y: number; w: number; h: number }): RectPx =>
    ({ x: r.x * W, y: r.y * H, w: r.w * W, h: r.h * H })
  const boxes = boxed.map((m) => toPx(m.box!))
  // 编号徽标贴框左上角外侧；贴图边缘时收回框内。
  const badges = boxes.map((b) => {
    const inside = b.x - BADGE / 2 < 0 || b.y - BADGE / 2 < 0
    return {
      x: inside ? b.x + 3 : b.x - BADGE / 2,
      y: inside ? b.y + 3 : b.y - BADGE / 2,
      w: BADGE,
      h: BADGE,
    }
  })
  const taken: RectPx[] = [...badges]
  return boxed.map((mark, i) => {
    const box = boxes[i]!
    const text = [mark.labelPrefix, chipText(mark)].filter(Boolean).join(' ')
    const chipW = estimateChipWidth(text)
    const candidates: RectPx[] = [
      { x: box.x + box.w + 6, y: box.y + 1, w: chipW, h: CHIP_H },
      { x: box.x + box.w - chipW, y: box.y - CHIP_H - 4, w: chipW, h: CHIP_H },
      { x: box.x, y: box.y + box.h + 4, w: chipW, h: CHIP_H },
      { x: box.x + box.w - chipW - 4, y: box.y + 4, w: chipW, h: CHIP_H },
    ]
    const insideImage = (c: RectPx) => c.x >= 0 && c.y >= 0 && c.x + c.w <= W && c.y + c.h <= H
    const free = (c: RectPx) => !taken.some((p) => overlap(c, p))
    const freeOfBoxes = (c: RectPx) => !boxes.some((b, j) => j !== i && overlap(c, b))
    let chip = candidates.find((c) => insideImage(c) && free(c) && freeOfBoxes(c))
      ?? candidates.find((c) => insideImage(c) && free(c))
    if (!chip) {
      chip = { ...candidates[0]! }
      while (!free(chip) && chip.y + CHIP_H + 4 < H) chip.y += CHIP_H + 4
    }
    taken.push(chip)
    return { mark, box, badge: badges[i]!, chip, text }
  })
})

const pxStyle = (r: RectPx) => ({
  left: `${r.x}px`, top: `${r.y}px`, width: `${r.w}px`, height: `${r.h}px`,
})

// 缺步条贴在本层框群正下方；放不下或没有框时回到左下角。
const missingStyle = computed(() => {
  const H = imgSize.value.h
  if (!placed.value.length || H <= 0) {
    return { bottom: '2px', left: '6px' }
  }
  const left = Math.min(...placed.value.map((p) => p.box.x))
  const top = Math.max(...placed.value.map((p) => p.box.y + p.box.h)) + 6
  if (top + 26 <= H) return { top: `${top}px`, bottom: 'auto', left: `${left}px` }
  return { bottom: '2px', left: '6px' }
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
  <div ref="layerEl" class="smp-layer">
    <template v-for="p in placed" :key="p.mark.key">
      <button
        type="button"
        class="smp-box"
        :class="[`is-${p.mark.tone}`, {
          'is-active': isActive(p.mark.key),
          'is-faded': activeKey !== null && activeKey !== undefined && !isActive(p.mark.key),
        }]"
        :style="pxStyle(p.box)"
        :title="markTitle(p.mark)"
        :tabindex="interactive ? 0 : -1"
        @click.stop="onSelect(p.mark.key)"
        @mouseenter="onHover(p.mark.key)"
        @mouseleave="onHover(null)"
      >
        <i v-if="p.mark.teacherOverride" class="smp-tag smp-tag--teacher">教师</i>
      </button>
      <span
        class="smp-badge"
        :class="`is-${p.mark.tone}`"
        :style="pxStyle(p.badge)"
      >{{ p.mark.index }}</span>
      <button
        type="button"
        class="smp-label"
        :class="`is-${p.mark.tone}`"
        :style="pxStyle(p.chip)"
        :title="markTitle(p.mark)"
        :tabindex="interactive ? 0 : -1"
        @click.stop="onSelect(p.mark.key)"
        @mouseenter="onHover(p.mark.key)"
        @mouseleave="onHover(null)"
      >{{ p.text }}<i v-if="p.mark.teacherOverride" class="smp-tag smp-tag--teacher-inline">教师</i></button>
    </template>
    <div v-if="missing.length" class="smp-missing" :style="missingStyle">
      缺
      <button
        v-for="mark in missing"
        :key="`missing-${mark.key}`"
        type="button"
        class="smp-badge smp-badge--inline is-danger"
        :class="{ 'smp-badge--part': mark.labelPrefix }"
        :title="markTitle(mark)"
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
.smp-box {
  position: absolute;
  box-sizing: border-box;
  display: block;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 3px;
  background: transparent;
  pointer-events: auto;
  cursor: default;
}
.smp-box.is-success { border-color: var(--color-success); }
.smp-box.is-danger { border-color: var(--color-danger); }
.smp-box.is-warning { border-color: var(--color-warning); border-style: dashed; }
.smp-box.is-active { border-width: 4px; z-index: 2; }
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
  padding: 0 7px;
  border: 1px solid;
  border-radius: 4px;
  overflow: hidden;
  font-size: var(--font-size-caption);
  line-height: 1;
  text-align: start;
  white-space: nowrap;
  text-overflow: ellipsis;
  pointer-events: auto;
  cursor: default;
}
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
}
.smp-tag--teacher {
  position: absolute;
  top: -10px;
  right: -6px;
  background: var(--primary);
  color: var(--card);
}
.smp-tag--teacher-inline {
  background: var(--primary);
  color: var(--card);
}
.smp-missing {
  position: absolute;
  bottom: 2px;
  left: 6px;
  z-index: 3;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid var(--color-danger);
  border-radius: 6px;
  background: color-mix(in srgb, var(--color-danger) 12%, var(--card));
  color: var(--color-danger);
  font-size: var(--font-size-caption);
}
.smp-missing .smp-badge { pointer-events: auto; }
</style>
