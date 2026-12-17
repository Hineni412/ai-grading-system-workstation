<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref, watch } from 'vue'
import type { PaperReview, PaperPoint, Quadrant } from '../../api/paper-review'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { pct, quadrantColors, quadrantNames } from './display'
const props = defineProps<{ review: PaperReview; cls: string }>()
defineEmits<{ go: [id: string] }>()
const parts = ref(false)
const points = computed<PaperPoint[]>(() => {
  if (parts.value) return props.review.items
  const grouped = new Set(props.review.groups.flatMap(g => g.parts))
  return [...props.review.items.filter(i => !grouped.has(i.id)), ...props.review.groups]
})
const present = computed(() => points.value.filter(p => p.r_rest != null))
const hasNegative = computed(() => present.value.some(point => (point.r_rest ?? 0) < 0))
const yTicks = computed(() => hasNegative.value
  ? [-1, -.8, -.6, -.4, -.2, 0, .2, .4, .6, .8, 1] : [0, .2, .4, .6, .8, 1])
function scaleY(value: number) { return 40 + (1 - value) * (hasNegative.value ? 130 : 260) }
const threshold = computed(() => scaleY(.4))
const legend: {key: Quadrant; text: string}[] = [
  {key:'good',text:'多数人会，没掌握的人被筛出来'}, {key:'free',text:'几乎都对，看不出差别'},
  {key:'high',text:'做对的学生多在高分段'}, {key:'suspect',text:'各分数段都容易错，建议核对题面和批改'},
]
function x(p: PaperPoint) { return 48 + p.rate * 836 }
function y(p: PaperPoint) { return scaleY(p.r_rest ?? 0) }
// 题号可能来自合并大题。按题号而非下标定位，切换小问后清掉旧焦点。
const hovered = ref<string>()
const focused = ref<string>()
watch(present, () => { hovered.value = focused.value = undefined })
const inspected = computed(() => {
  const point = present.value.find(item => item.id === (hovered.value ?? focused.value))
  if (!point) return
  const text = `${point.id} · ${pct(point.rate)} · 区分度 ${point.r_rest}`
  const width = Math.min(790, 24 + Array.from(text).reduce((size, char) =>
    size + (char.charCodeAt(0) > 255 ? 15 : 9), 0))
  return { text, width, left: Math.max(48, Math.min(884 - width, x(point) - width / 2)), x: x(point), y: y(point) }
})
const labeled = computed(() => {
  const placed: {x: number; y: number; w: number; h: number}[] = []
  for (const point of present.value) placed.push({ x: x(point) - 7, y: y(point) - 7, w: 14, h: 14 })
  const offsets = [{dx:8,dy:-6,anchor:'start'}, {dx:8,dy:13,anchor:'start'}, {dx:-8,dy:-6,anchor:'end'}, {dx:0,dy:-12,anchor:'middle'}, {dx:0,dy:21,anchor:'middle'}]
  return present.value.map(point => {
    let labelX = x(point), labelY = y(point)-6, anchor = 'middle', showLabel = false
    for (const offset of offsets) {
      const tx = x(point)+offset.dx, ty = y(point)+offset.dy
      const w = point.id.length*7+4, h = 14
      const bx = offset.anchor==='end' ? tx-w : offset.anchor==='middle' ? tx-w/2 : tx
      const box = {x:bx,y:ty-h+2,w,h}
      const hit = placed.some(b=>box.x<b.x+b.w && box.x+box.w>b.x && box.y<b.y+b.h && box.y+box.h>b.y)
      if (!hit && box.x>=46 && box.x+box.w<=886 && box.y>=32 && box.y+h<=301) {
        showLabel = true
        labelX=tx; labelY=ty; anchor=offset.anchor; placed.push(box); break
      }
    }
    return {...point,labelX,labelY,anchor,showLabel}
  })
})
</script>
<template>
  <section class="pr-card">
    <header>
      <div class="pr-method-trigger">
        <h2>难度与区分度</h2>
        <AppHelpTooltip label="得分率与区分度口径">
          <p>横轴为本场得分率，反映这批学生的作答情况。</p>
          <p>区分度衡量本项得分与其余题总分的相关程度。按小问查看时，其余题总分也排除同一大题的所有小问。</p>
        </AppHelpTooltip>
      </div>
      <TCheckbox v-if="review.groups.length" class="pr-hint" v-model="parts"> 按小问显示</TCheckbox>
    </header>
    <StatePanel v-if="!present.length" compact kind="empty" title="区分度数据不足，暂时无法绘制散点图"
      description="可在逐题评价中查看得分率与已保存的错法。" />
    <div v-else class="pr-scatter-body">
      <svg viewBox="0 0 900 344" class="pr-scatter" role="group" :aria-label="`难度与区分度散点图，${present.length} 个点`">
        <rect x="633.2" y="40" width="250.8" :height="threshold - 40" fill="var(--color-success)" opacity=".06" />
        <rect x="48" :y="threshold" width="585.2" :height="300 - threshold" fill="var(--color-danger)" opacity=".05" />
        <line x1="633.2" x2="633.2" y1="40" y2="300" stroke="var(--color-border-strong)" stroke-dasharray="5 4" />
        <line x1="48" x2="884" :y1="threshold" :y2="threshold" stroke="var(--color-border-strong)" stroke-dasharray="5 4" />
        <line v-if="hasNegative" x1="48" x2="884" :y1="scaleY(0)" :y2="scaleY(0)" stroke="var(--color-border-strong)" />
        <text x="638" y="52" font-size="10" fill="var(--color-text-muted)">0.7</text>
        <path d="M48 40V300H884" stroke="var(--color-border-strong)" fill="none" />
        <text v-for="t in [0,.2,.4,.6,.8,1]" :key="'x'+t" :x="48+t*836" y="317" text-anchor="middle" font-size="10" fill="var(--color-text-muted)">{{ t.toFixed(1) }}</text>
        <text v-for="t in yTicks" :key="'y'+t" x="40" :y="scaleY(t)+3" text-anchor="end" font-size="10" fill="var(--color-text-muted)">{{ t.toFixed(1) }}</text>
        <text x="466" y="339" text-anchor="middle" font-size="12" fill="var(--color-text-secondary)">得分率（越右越容易）</text><text transform="rotate(-90 14 170)" x="14" y="170" text-anchor="middle" font-size="12" fill="var(--color-text-secondary)">区分度（越高越能分出强弱）</text>
        <text x="54" y="55" font-size="12" fill="var(--color-info)">有难度·能区分</text><text x="878" y="55" font-size="12" text-anchor="end" fill="var(--color-success)">基础能区分</text><text x="54" y="293" font-size="12" fill="var(--color-danger)">可疑</text><text x="878" y="293" font-size="12" text-anchor="end" fill="var(--color-text-muted)">送分</text>
        <line v-if="inspected" :x1="inspected.x" :x2="inspected.x" y1="29" :y2="inspected.y-10"
          stroke="var(--color-accent)" stroke-dasharray="3 3" opacity=".55" pointer-events="none" />
        <g v-for="p in labeled" :key="p.id" class="pr-scatter-point"
          @mouseenter="hovered = p.id" @mouseleave="hovered = undefined"
          @focus="hovered = undefined; focused = p.id" @blur="focused = undefined"
          role="button" tabindex="0" :aria-label="`${p.id}，得分率 ${pct(p.rate)}，区分度 ${p.r_rest}，查看逐题评价`" @click="$emit('go',p.id)" @keydown.enter.prevent="$emit('go',p.id)" @keydown.space.prevent="$emit('go',p.id)">
          <circle :cx="x(p)" :cy="y(p)" r="12" fill="transparent" />
          <circle v-if="'parts' in p" :cx="x(p)" :cy="y(p)" r="9" fill="none" :stroke="quadrantColors[p.quadrant]" />
          <circle :cx="x(p)" :cy="y(p)" r="5" :fill="quadrantColors[p.quadrant]" />
          <text v-if="p.showLabel" :x="p.labelX" :y="p.labelY" :text-anchor="p.anchor" font-size="11" fill="var(--color-text-secondary)">{{ p.id }}</text>
        </g>
        <g v-if="inspected" class="pr-scatter-reading" pointer-events="none" aria-hidden="true">
          <rect :x="inspected.x - 11" :y="inspected.y - 11" width="22" height="22" rx="3" fill="none" stroke="var(--color-accent)" stroke-width="2" />
          <rect :x="inspected.left" y="3" :width="inspected.width" height="26" rx="6" fill="var(--color-text-primary)" />
          <text :x="inspected.left + inspected.width / 2" y="21" text-anchor="middle" font-size="15"
            fill="var(--color-bg-surface)">{{ inspected.text }}</text>
        </g>
      </svg>
      <aside class="pr-legend"><div v-for="entry in legend" :key="entry.key"><b :style="{color:quadrantColors[entry.key]}">● {{ quadrantNames[entry.key] }}</b><p>{{ entry.text }}</p></div><p class="pr-hint">带外圈的点是合并大题。{{ cls ? '散点图按全场计算。' : '' }}{{ points.length - present.length ? `${points.length-present.length} 项数据不足，未画点。` : '' }}</p></aside>
    </div>
  </section>
</template>
