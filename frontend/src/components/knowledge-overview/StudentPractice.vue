<script setup lang="ts">
import { computed, ref } from 'vue'
import type { PortraitPractice, PracticeEvent } from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'

const props = defineProps<{ items: PortraitPractice[]; single: boolean }>()
const emit = defineEmits<{ paper: [title: string, events: PracticeEvent[], selected: PracticeEvent, trigger: Event] }>()
const modes = [
  { key: 'priority', title: '优先补练', note: '跨场再错，最近一次仍有失分' },
  { key: 'retest', title: '待复测', note: '失分后暂无其他场次的有效作答' },
  { key: 'improved', title: '已有改善', note: '后续考试有完成记录，最近一次没有独立失分' },
] as const
const groups = computed(() => modes.map(mode => ({
  ...mode, items: props.items.filter(item => item.status === mode.key),
})))
const selected = ref<PortraitPractice['status']>(groups.value.find(g => g.items.length)?.key ?? 'priority')
const current = computed(() => groups.value.find(group => group.key === selected.value)!)
const expanded = ref(false)
const visible = computed(() => expanded.value ? current.value.items : current.value.items.slice(0, 3))
function choose(key: PortraitPractice['status']) {
  selected.value = key
  expanded.value = false
}
function question(e: PracticeEvent) {
  return (e.session_name.replace(/学情反馈$/, '') || e.session_name) + ' · ' + e.question_id
}
function latestFailure(item: PortraitPractice) { return item.events.find(e => e.lost)! }
</script>

<template>
  <section class="practice" aria-label="补练与复测">
    <div class="practice-head">
      <strong v-if="single">本场失分步骤 · {{ items.length }} 项</strong>
      <div v-else class="app-segmented" role="group" aria-label="补练范围">
        <button v-for="group in groups" :key="group.key" type="button" :aria-pressed="selected === group.key"
          @click="choose(group.key)">{{ group.title }} {{ group.items.length }}</button>
      </div>
      <AppButton v-if="current.items.length > 3" size="small" variant="ghost"
        :aria-expanded="expanded" @click="expanded = !expanded">
        {{ expanded ? '收起' : '全部 ' + current.items.length + ' 项' }}
      </AppButton>
    </div>
    <small v-if="!items.length">暂无可明确定位到关键步骤的独立失分。</small>
    <small v-else-if="single">单场只列本次失分。切回本学期累计可看跨场复现和改善。</small>
    <small v-else>{{ current.items.length ? current.note : '当前没有' + current.title + '的步骤' }}</small>
    <div v-for="item in visible" :key="item.key" class="practice-row">
      <div>
        <strong>{{ item.name }}</strong>
        <small>{{ item.exam_count }} 场 · 失分 {{ item.losses }} 个小问</small>
        <small v-if="item.cause">{{ item.cause }} {{ item.cause_count }} 次</small>
      </div>
      <div class="sources">
        <button type="button" class="app-text-action" :title="'查看原卷 · ' + question(latestFailure(item))"
          @click="emit('paper', item.name, item.events, latestFailure(item), $event)">
          最近失分 · {{ question(latestFailure(item)) }}
        </button>
        <button v-if="item.status === 'improved'" type="button" class="app-text-action later"
          :title="'查看原卷 · ' + question(item.events[0]!)"
          @click="emit('paper', item.name, item.events, item.events[0]!, $event)">
          后续完成 · {{ question(item.events[0]!) }}
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.practice { border-bottom: 1px solid var(--color-border-default); padding-bottom: var(--space-2); font-size: var(--font-size-dense); }
.practice-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; margin-bottom: var(--space-1); }
.practice-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 36%); gap: var(--space-2); align-items: center; padding-block: var(--space-2); }
.practice-row + .practice-row { border-top: 1px solid var(--color-border-default); }
.practice-row strong { display: block; overflow-wrap: anywhere; font-weight: var(--font-weight-semibold); }
small { color: var(--color-text-secondary); font-size: var(--font-size-caption); margin-right: var(--space-2); }
.sources { display: grid; justify-items: end; }
.sources button { display: block; max-width: 100%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-align: right; font-size: var(--font-size-caption); }
.later { color: var(--color-success); }
@container (max-width: 500px) {
  .practice-row { grid-template-columns: 1fr; gap: 0; }
  .sources { justify-items: start; }
}
</style>
