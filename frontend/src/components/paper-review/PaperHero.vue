<script setup lang="ts">
import { X } from '@lucide/vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { computed, nextTick, ref } from 'vue'
import type { PaperReview, PaperDimension } from '../../api/paper-review'
import { dimensionRules, dimLine, pct, questionTypeName } from './display'
const props = defineProps<{ review: PaperReview; cls: string }>()
defineEmits<{ go: [id: string] }>()
const openKey = ref<PaperDimension['key'] | null>(null)
const detail = ref<HTMLElement | null>(null)
let dimensionTrigger: HTMLElement | SVGElement | null = null
const open = computed(() => props.review.dimensions.find(d => d.key === openKey.value))
const issueRows = computed(() => props.review.dimensions.flatMap(d => d.issues.map(issue => ({ key: d.key, name: d.name, issue }))))
const naCount = computed(() => props.review.dimensions.filter(d => d.status === 'na').length)
const statusStyles = {
  attention: { label: '需关注', chip: 'amber', tone: 'warning' },
  ok: { label: '正常', chip: 'good', tone: 'success' },
  na: { label: '数据不足', chip: 'na', tone: 'neutral' },
} as const
function angle(i: number) { return -Math.PI / 2 + i * 2 * Math.PI / props.review.dimensions.length }
function pt(i: number, radius: number) {
  const a = angle(i)
  return { x: 170 + 76 * radius * Math.cos(a), y: 126 + 76 * radius * Math.sin(a) }
}
function ring(radius: number) { return props.review.dimensions.map((_, i) => `${pt(i, radius).x},${pt(i, radius).y}`).join(' ') }
const axes = computed(() => props.review.dimensions.map((d, i) => ({
  dimension: d, end: pt(i, 1), label: pt(i, 1.32),
  anchor: Math.abs(Math.cos(angle(i))) < .2 ? 'middle' : Math.cos(angle(i)) > 0 ? 'start' : 'end',
  labelDy: Math.sin(angle(i)) > .2 ? 4 : -4,
  point: d.status === 'na' ? null : pt(i, d.status === 'ok' ? 1 : .55),
})))
const radarEdges = computed(() => axes.value.flatMap((axis, i) => {
  const next = axes.value[(i + 1) % axes.value.length]
  return axis.point && next?.point ? [{ key: axis.dimension.key, from: axis.point, to: next.point }] : []
}))
const radarPolygon = computed(() => axes.value.flatMap(axis => axis.point ? [`${axis.point.x},${axis.point.y}`] : []).join(' '))
const alphaLine = computed(() => {
  const r = props.review.reliability
  if (!r) return '信度 α 数据不足'
  return `信度 α ${r.alpha.toFixed(2)} · ${r.alpha >= 0.8 ? '较好' : r.alpha >= 0.6 ? '可接受' : '偏低'}`
})
function partLabel(parent: string, part: string) { return part.startsWith(parent) ? part.slice(parent.length) : part }
function openDim(key: PaperDimension['key'], event: Event) {
  const trigger = event.currentTarget
  dimensionTrigger = trigger instanceof HTMLElement || trigger instanceof SVGElement ? trigger : null
  openKey.value = key
  void nextTick(() => {
    if (openKey.value !== key || !detail.value) return
    detail.value.focus({ preventScroll: true })
    if (!detail.value.classList.contains('fx-disclosure-enter-active')) revealDimension()
  })
}
function revealDimension() {
  if (document.activeElement === detail.value) detail.value?.scrollIntoView({ block: 'nearest' })
}
function toggle(key: PaperDimension['key'], event: Event) {
  if (openKey.value === key) openKey.value = null
  else openDim(key, event)
}
async function closeDim() {
  openKey.value = null
  const trigger = dimensionTrigger
  await nextTick()
  trigger?.focus()
}
</script>
<template>
  <section class="pr-card pr-hero">
    <div class="pr-overview">
      <figure class="pr-radar">
        <svg viewBox="0 0 340 252" role="group" aria-label="试卷评价六项检查雷达图，外圈正常，内圈需关注，数据不足的维度留空">
          <g aria-hidden="true">
            <polygon v-for="radius in [.55, 1]" :key="radius" :points="ring(radius)" fill="none" stroke="var(--color-border-default)" />
            <line v-for="axis in axes" :key="axis.dimension.key" x1="170" y1="126" :x2="axis.end.x" :y2="axis.end.y" stroke="var(--color-border-default)" :stroke-dasharray="axis.point ? undefined : '3 3'" />
            <polygon v-if="!naCount && axes.length" :points="radarPolygon" fill="color-mix(in srgb, var(--color-accent) 12%, transparent)" />
            <line v-for="edge in radarEdges" :key="edge.key" :x1="edge.from.x" :y1="edge.from.y" :x2="edge.to.x" :y2="edge.to.y" stroke="var(--color-accent)" stroke-width="1.6" />
          </g>
          <g v-for="axis in axes" :key="axis.dimension.key" class="pr-axis" :class="{ on: openKey === axis.dimension.key }" tabindex="0" role="button" :aria-label="`${axis.dimension.name}：${statusStyles[axis.dimension.status].label}，查看详情`" :aria-expanded="openKey === axis.dimension.key" @click="toggle(axis.dimension.key, $event)" @keydown.enter.prevent="toggle(axis.dimension.key, $event)" @keydown.space.prevent="toggle(axis.dimension.key, $event)">
            <circle v-if="axis.point" :cx="axis.point.x" :cy="axis.point.y" r="4" :fill="axis.dimension.status === 'ok' ? 'var(--color-success)' : 'var(--color-warning-mark)'" stroke="var(--color-bg-surface)" stroke-width="1.5" />
            <text :x="axis.label.x" :y="axis.label.y + axis.labelDy" :text-anchor="axis.anchor" class="pr-axis-name">{{ axis.dimension.name }}</text>
            <text :x="axis.label.x" :y="axis.label.y + axis.labelDy + 17" :text-anchor="axis.anchor" class="pr-axis-status" :class="statusStyles[axis.dimension.status].chip">{{ statusStyles[axis.dimension.status].label }}</text>
          </g>
        </svg>
        <figcaption class="pr-hint">外圈正常 · 内圈需关注<span v-if="naCount"> · 数据不足留空</span></figcaption>
      </figure>
      <div class="pr-issues">
        <h2>{{ issueRows.length ? `需关注 ${issueRows.length} 项` : naCount === review.dimensions.length
          ? '数据不足，暂无法判定' : '已检查项目未发现需关注的问题' }}</h2>
        <p class="pr-hero-meta">
          <span class="pr-sample-meta">
            <span class="pr-hint">参考人数 {{ review.students }} 名（完整评分） · {{ review.items.length }} 个评分项</span>
            <span v-if="review.small_sample" class="pr-sample-note">人数较少，区分度等指标仅供参考</span>
          </span>
          <span class="pr-hint pr-method-trigger">{{ alphaLine }}
            <AppHelpTooltip label="信度 α 口径"><p>衡量整题总分的内部一致性，供单独参考。</p></AppHelpTooltip>
          </span>
          <span v-if="cls" class="pr-hint">需关注判定按全场计算</span>
          <span v-if="naCount" class="pr-hint">{{ naCount }} 项数据不足，未判定</span>
        </p>
        <p v-if="!issueRows.length" class="pr-hint">选择一项检查，查看判定依据和数据。</p>
        <div class="pr-issue-list">
          <div v-for="(row, i) in issueRows" :key="i" class="pr-issue-row">
            <button class="pr-chip" @click="openDim(row.key, $event)">{{ row.name }}</button>
            <div class="pr-issue-text"><span>{{ row.issue.text }}</span><button v-for="id in row.issue.items" :key="id" class="pr-chip" @click="$emit('go', id)">{{ id }}</button></div>
          </div>
        </div>
      </div>
    </div>
    <div class="pr-dim-grid">
      <button v-for="d in review.dimensions" :key="d.key" class="pr-dim-card app-notice-trigger" :data-tone="statusStyles[d.status].tone" :class="{ on: openKey === d.key }" :aria-expanded="openKey === d.key" @click="toggle(d.key, $event)">
        <span class="pr-dim-head"><b>{{ d.name }}</b><span class="pr-chip" :class="statusStyles[d.status].chip">{{ statusStyles[d.status].label }}</span></span>
        <span class="pr-dim-line" :title="dimLine(d)">{{ dimLine(d) }}</span>
      </button>
    </div>
  </section>
  <Transition name="fx-disclosure" @after-enter="revealDimension">
    <section v-if="open" ref="detail" tabindex="-1" :aria-label="`${open.name}详情`" class="pr-card pr-dim-panel app-notice-detail"
      @keydown.esc.stop.prevent="closeDim"
      :class="{ 'app-notice': open.status === 'na' }" :data-tone="statusStyles[open.status].tone">
      <AppIconButton size="small" class="pr-close" label="关闭维度详情" @click="closeDim"><X :size="16" aria-hidden="true" /></AppIconButton>
      <h3>{{ open.name }} · {{ statusStyles[open.status].label }}</h3>
      <p v-if="open.status === 'na'" class="pr-hint">该维度数据不足，未判定。</p>
      <template v-else-if="open.key === 'coverage'">
        <div v-for="s in open.detail.sections" :key="s.section" class="pr-cov-row"><b>{{ s.section }}</b><span class="pr-bar"><i :style="{width: `${s.ratio*100}%`}"></i></span><b>{{ pct(s.ratio,0) }}</b><span><span v-for="g in s.suggestions.slice(0,2)" :key="g.in_key" class="pr-cov-swap">可考虑用 {{ g.in_name.replace(/^题型·/, '') }} 换 {{ g.out_name.replace(/^题型·/, '') }}</span></span></div>
        <a href="#paper-coverage">查看全部题型 ↓</a>
      </template>
      <template v-else-if="open.key === 'time_fit'">
        <div class="pr-gauge"><span class="pr-gauge-pointer" :style="{left: `${Math.min(open.detail.share,.45)/.45*100}%`}">▼ {{ pct(open.detail.share,0) }}</span><span class="pr-gauge-label" :style="{left: `${10/45*100}%`}">10%</span></div>
        <p>最后一题 {{ open.detail.last_item }}：{{ open.detail.last_item_blank_mid }} 名中档生空白</p><p class="pr-hint">空白也可能因为不会做，不全是时间不够。</p>
        <template v-if="open.detail.order_inversions.length">
          <p class="pr-hint">题序倒挂（不计入需关注）</p>
          <p v-for="inv in open.detail.order_inversions" :key="inv.earlier">{{ questionTypeName(inv.type) }} {{ inv.earlier }} 得分率 {{ pct(inv.earlier_rate, 0) }}，排在更容易的 {{ inv.later }}（{{ pct(inv.later_rate, 0) }}）前面</p>
        </template>
      </template>
      <template v-else-if="open.key === 'distribution'">
        <svg class="pr-hist" viewBox="0 0 560 160" role="img" aria-label="得分率直方图">
          <rect x="308" y="14" width="168" height="114" fill="var(--color-success-subtle)" /><text x="472" y="11" text-anchor="end" font-size="12" fill="currentColor" class="good">均分合适区间 55至85%</text>
          <g v-for="(count,i) in open.detail.bins" :key="i"><rect :x="i*56+8" :y="128-100*count/Math.max(...open.detail.bins,1)" width="40" :height="100*count/Math.max(...open.detail.bins,1)" rx="3" :fill="i<4 ? 'var(--color-danger)' : 'var(--color-accent)'" /><text :x="i*56+28" y="148" text-anchor="middle" font-size="12">{{ i*10 }}%</text><text :x="i*56+28" :y="123-100*count/Math.max(...open.detail.bins,1)" text-anchor="middle" font-size="12">{{ count || '' }}</text></g>
          <line :x1="open.detail.mean*560" :x2="open.detail.mean*560" y1="14" y2="128" stroke="var(--color-text-primary)" stroke-dasharray="4 3" />
        </svg><p class="pr-hint">红色 = 得分率低于 40% · 阴影 = 均分合适区间 · 均分 {{ pct(open.detail.mean,0) }}</p>
        <p class="pr-hint">得分率不低于 95% 的学生占 {{ pct(open.detail.ceiling_share, 0) }}（超过 15% 算高分段拉不开）；低于 40% 的占 {{ pct(open.detail.floor_share, 0) }}，标准差 {{ open.detail.sd }}，主要反映这批学生，只作参考。</p>
      </template>
      <template v-else-if="open.key === 'basic_hits'">
        <div v-for="group in [{name:'得分率 40%–85%',ids:open.detail.hit_items,color:'good'}, {name:`送分 >85%（合计占全卷 ${pct(open.detail.easy_share, 0)}）`,ids:open.detail.too_easy,color:'na'}, {name:'低于 40%',ids:open.detail.weak,color:'red'}]" :key="group.name"><p>{{ group.name }}（{{ group.ids.length }}）</p><button v-for="id in group.ids" :key="id" class="pr-chip" :class="group.color" @click="$emit('go',id)">{{ id }}</button></div>
      </template>
      <template v-else-if="open.key === 'discrimination'"><button v-for="id in open.detail.low" :key="id" class="pr-chip red" @click="$emit('go',id)">{{ id }}</button><p v-if="!open.detail.low.length">没有区分偏低的评分项。</p></template>
      <template v-else-if="open.key === 'independence'">
        <p v-if="open.detail.method !== 'local_content_v1'" class="pr-hint">这是旧版评价结果，重启应用后更新。</p>
        <p v-else-if="open.detail.pairs.length">已确认重复 {{ open.detail.overlap_points }} / {{ review.full_score }} 分，占 {{ pct(open.detail.share) }}。</p>
        <p v-else>未发现可自动确认的重复题。</p>
        <p class="pr-hint">纯本地计算，不调用 AI。未发现重复只表示暂无自动确认的重复，不表示每题知识点完全不同。</p>
        <p v-if="open.detail.missing_items.length" class="pr-hint">{{ open.detail.missing_items.join('、') }} 缺少可比较的内容资料，未自动判重。</p>
        <div v-for="p in open.detail.pairs" :key="`${p.a_label}-${p.b_label}`" class="pr-ind-line">
          <p><button class="pr-chip" @click="$emit('go', p.a)">{{ p.a_label }}</button> 保留；<button class="pr-chip red" @click="$emit('go', p.b)">{{ p.b_label }}</button> 计入重复 {{ p.points }} 分</p>
          <p>{{ p.reason }}。只计已确认的部分，其余要求保留。</p>
          <p class="pr-hint">评分项作答联动 {{ p.q3 == null ? '无法估计' : p.q3.toFixed(2) }}，不作为判重条件。</p>
        </div>
        <p class="pr-hint">已读取 {{ open.detail.content_items }} / {{ open.detail.total_items }} 个评分项的内容资料。联动统计使用 {{ open.detail.statistics_students }} 名完整作答学生；不足 10 人时只评价内容。</p>
        <template v-if="open.detail.chains.length">
          <p class="pr-hint">大题内连锁失分（提示，不计入需关注；前问结果被后问使用时属正常设计）</p>
          <p v-for="c in open.detail.chains" :key="c.parent" class="pr-ind-line">{{ c.parent }}：{{ partLabel(c.parent, c.from) }} 得 0 分的 {{ c.zero_from }} 人中 {{ c.zero_both }} 人 {{ partLabel(c.parent, c.to) }} 也得 0 分（其余学生 {{ pct(c.others_rate, 0) }}）</p>
        </template>
      </template>
      <div class="pr-dimension-method pr-hint">
        <h4>判定口径</h4>
        <p v-for="rule in dimensionRules[open.key]" :key="rule">{{ rule }}</p>
      </div>
    </section>
  </Transition>
</template>
