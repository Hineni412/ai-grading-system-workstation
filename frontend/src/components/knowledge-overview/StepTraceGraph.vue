<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import { Maximize2, GitFork } from '@lucide/vue'
import type { KeyStepHotspot, StepTrace, TraceTone } from '../../api/step-diagnosis'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import { highlighted, rate, toneLabel, traceEdges, traceLanes, type TraceEdge } from './step-trace'
import './step-trace.css'

const props = defineProps<{
  trace: StepTrace; root: string; selected: string; personal?: boolean
  exam?: KeyStepHotspot; hasSemester?: boolean; full?: boolean
}>()
const emit = defineEmits<{ select: [key: string]; back: [] }>()
const board = ref<HTMLElement>()
const expanded = ref(false)
const measured = defineModel<boolean>('measured', { default: false })
const hover = ref('')
const edges = shallowRef<TraceEdge[]>([])
const path = computed(() => props.trace.paths[props.root] ?? {})
const tones: TraceTone[] = ['hot', 'warn', 'ok', 'check']
const lanes = computed(() => traceLanes(props.trace, props.root, measured.value, !!props.exam && !props.full,
  props.exam && !props.full ? props.selected : props.root).map(group => ({
  ...group, items: group.items.map(n => ({
    ...n, ...(props.exam && n.key === props.root ? { independent: props.exam.independent, observed: props.exam.observed } : {}),
    tone: path.value[n.key]!.tone,
  })),
})))
const focus = computed(() => hover.value || props.selected)
const marked = computed(() => highlighted(edges.value, focus.value))
function label(tone: TraceTone, root: boolean) {
  if (tone === 'hot') return props.personal ? '反复' : root ? '高频' : '共卡'
  return tone === 'warn' && props.personal ? '单次' : toneLabel[tone]
}
function draw() {
  edges.value = board.value ? traceEdges(board.value, props.trace, props.root) : []
}
function center() {
  const canvas = board.value?.parentElement
  if (canvas) canvas.scrollTop = Math.max(0, (canvas.scrollHeight - canvas.clientHeight) / 2)
  draw()
}
useResizeObserver(board, draw)
onMounted(center)
watch(lanes, () => {
  hover.value = ''
  edges.value = []
  if (measured.value && path.value[props.selected]?.tone === 'check') emit('select', props.root)
  center()
}, { flush: 'post' })
</script>

<template>
  <section class="trace-graph" :class="{ 'is-compact': exam && !full, 'is-full': full }" aria-label="关键步骤溯源">
    <header class="trace-tools">
      <strong><GitFork :size="15" /> 卡点溯源</strong>
      <div class="trace-switch" role="group" aria-label="溯源范围">
        <button type="button" :aria-pressed="!measured" @click="measured = false">全部学科溯源</button>
        <button type="button" :aria-pressed="measured" @click="measured = true">仅看有实测节点</button>
      </div>
      <button v-if="!full" type="button" class="trace-expand" @click="expanded = true"><Maximize2 :size="13" /> 展开全幅</button>
    </header>
    <div class="trace-legend">
      <span v-for="tone in tones" :key="tone" :class="'trace-' + tone"><i />{{ personal ? label(tone, false) : toneLabel[tone] }}</span>
      <small v-if="exam">{{ hasSemester ? '当前步取本场，先修步取同册学期记录' : '未关联学期，仅使用本场记录' }}</small>
    </div>
    <div class="trace-canvas">
      <div ref="board" class="trace-board" :style="{ '--lanes': lanes.length }">
        <svg class="trace-wires" aria-hidden="true">
          <path v-for="edge in edges" :key="edge.from + ':' + edge.to" :d="edge.d"
            :class="['trace-' + edge.tone, { faded: !marked.has(edge.from) || !marked.has(edge.to) }]" />
        </svg>
        <div v-for="group in lanes" :key="group.title" class="trace-lane">
          <h4>{{ group.title }}</h4>
          <div class="trace-cards">
            <button v-for="node in group.items" :key="node.key" type="button" :data-trace-key="node.key"
              class="trace-card" :class="['trace-' + node.tone, { faded: edges.length && !marked.has(node.key) }]"
              :aria-pressed="selected === node.key" @click="emit('select', node.key)"
              @mouseenter="hover = node.key" @mouseleave="hover = ''" @focus="hover = node.key" @blur="hover = ''">
              <span class="trace-caption"><span>{{ node.chapter }}</span>
                <b v-if="node.observed">{{ label(node.tone, node.key === root) }}</b></span>
              <strong>{{ node.name }}</strong>
              <span v-if="!node.observed" class="trace-unseen">缺少证据 · 建议排查</span>
              <span v-else-if="personal">失分 {{ node.independent }} 次 · 做到 {{ node.met }} 次<br>失分率 <b>{{ rate(node) }}%</b></span>
              <template v-else>
                <span class="trace-meter"><i :style="{ width: rate(node) + '%' }" /></span>
                <span class="trace-qty"><b>{{ rate(node) }}%</b> {{ node.independent }}/{{ node.observed }} 人</span>
              </template>
              <span v-if="node.process_count && !(exam && node.key === root)">含过程失误 {{ node.process_count }} {{ personal ? '次' : '人' }}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
    <footer v-if="full && $slots.selection" class="trace-selection">
      <div aria-live="polite"><slot name="selection" /></div>
      <AppButton size="small" @click="emit('back')">返回查看详情</AppButton>
    </footer>
    <footer v-else class="trace-foot">
      <template v-if="measured">隐藏缺少证据的步骤后，断开的路径不跨步连线。</template>
      <template v-else>从右向左排查 · 连线表示先修关系。失分率只计有完成或独立失分记录的{{ personal ? '小问' : '学生' }}。</template>
    </footer>
    <AppDialog v-if="expanded && !full" v-model:open="expanded" layout="fullscreen" :title="trace.nodes[root]?.name + ' · 卡点溯源'">
      <StepTraceGraph v-model:measured="measured" :trace="trace" :root="root" :selected="selected" :personal="personal"
        :exam="exam" :has-semester="hasSemester" full @select="emit('select', $event)" @back="expanded = false">
        <template v-if="$slots.selection" #selection><slot name="selection" /></template>
      </StepTraceGraph>
    </AppDialog>
  </section>
</template>
