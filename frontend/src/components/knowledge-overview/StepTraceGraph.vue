<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Maximize2, GitFork } from '@lucide/vue'
import type { KeyStepHotspot, LossSource, StepTrace } from '../../api/step-diagnosis'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import { traceBranches } from './step-trace'
import RootCauseChain from './RootCauseChain.vue'
import './step-trace.css'

const props = defineProps<{
  trace: StepTrace; root: string; selected: string; personal?: boolean
  exam?: KeyStepHotspot; hasSemester?: boolean; full?: boolean
  include?: (source: LossSource) => boolean
}>()
const emit = defineEmits<{ select: [key: string, sources?: LossSource[]]; back: []; compare: [key: string, student: string] }>()
const expanded = ref(false)
const measured = defineModel<boolean>('measured', { default: false })
const active = ref('')
const branches = computed(() => traceBranches(props.trace, props.root, props.personal, props.include))
const repeated = computed(() => branches.value.filter(item => item.repeated))
const visible = computed(() => measured.value && repeated.value.length ? repeated.value : branches.value)
function select(id: string) {
  active.value = id
  emit('select', id || props.root, visible.value.find(item => item.id === id)?.sources)
}
function compare(id: string) {
  const source = branches.value.find(item => item.id === id)?.sources.find(s => s.repeated)
  if (!source) return
  expanded.value = false
  select(id)
  emit('compare', id, source.student_id)
}
watch(() => [props.trace, props.root, props.include], () => { active.value = '' })
watch(visible, items => {
  if (active.value && !items.some(item => item.id === active.value)) select('')
})
</script>

<template>
  <section v-if="branches.length" class="trace-graph" :class="{ 'is-compact': exam && !full, 'is-full': full }" aria-label="关键步骤溯源">
    <header class="trace-tools">
      <strong><GitFork :size="15" /> 卡点溯源</strong>
      <div v-if="repeated.length" class="trace-switch" role="group" aria-label="溯源范围">
        <button type="button" :aria-pressed="!measured" @click="measured = false">全部实测失分</button>
        <button type="button" :aria-pressed="measured" @click="measured = true">有跨场再错</button>
      </div>
      <button v-if="!full" type="button" class="trace-expand" @click="expanded = true"><Maximize2 :size="13" /> 展开全幅</button>
    </header>
    <div v-if="exam" class="trace-legend">
      <small>本场 {{ exam.independent }} 人失分{{ hasSemester ? '，跨场对照取同册学期记录' : '' }}</small>
    </div>
    <div class="trace-canvas">
      <RootCauseChain :title="trace.nodes[root]!.name" :branches="visible" :personal="personal"
        :selected="active || (selected === root ? '' : selected)" @select="select" @compare="compare" />
    </div>
    <footer v-if="full && $slots.selection" class="trace-selection">
      <div aria-live="polite"><slot name="selection" /></div>
      <AppButton size="small" @click="emit('back')">返回查看详情</AppButton>
    </footer>
    <AppDialog v-if="expanded && !full" v-model:open="expanded" layout="fullscreen" :title="trace.nodes[root]?.name + ' · 卡点溯源'">
      <StepTraceGraph v-model:measured="measured" :trace="trace" :root="root" :selected="selected" :personal="personal"
        :exam="exam" :has-semester="hasSemester" :include="include" full
        @select="(key, sources) => { active = sources ? key : ''; emit('select', key, sources) }"
        @compare="compare" @back="expanded = false">
        <template v-if="$slots.selection" #selection><slot name="selection" /></template>
      </StepTraceGraph>
    </AppDialog>
  </section>
</template>
