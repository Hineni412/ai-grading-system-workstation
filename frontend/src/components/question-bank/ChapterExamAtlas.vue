<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowDown, ArrowUp, ChevronRight, Target, TrendingUp } from '@lucide/vue'
import type { ChapterExamProfile, ChapterExamSection as Section } from '../../api/question-bank'
import {
  coverageCount, coverageHint, difference, percent, priorityCount, sectionName, sectionNumber,
  signed, stages, type ExamEvidence,
} from './chapterExamData'

const props = defineProps<{ profile: ChapterExamProfile; selected?: Section; evidence: ExamEvidence }>()
defineEmits<{ select: [section: Section] }>()
const sorting = { book:'教材顺序', midterm:'期中出卷率', final:'期末出卷率', delta:'期末变化', priority:'优先讲' }
type Sort = keyof typeof sorting
const order = ref<Sort>('book')
const ascending = ref(false)
function sort(key: Sort) {
  ascending.value = key !== 'book' && key === order.value && !ascending.value
  order.value = key
}
const rows = computed(() => props.profile.chapters.flatMap(chapter => chapter.sections.map(s => {
  const midterm = s.coverage.midterm.percent
  const final = s.coverage.final.percent
  return { chapter, s, midterm, final, delta:difference(s), priority:priorityCount(s, props.evidence),
    steady:midterm !== null && final !== null ? Math.min(midterm,final) : null }
})))
type Row = typeof rows.value[number]
function ordered(key: Exclude<Sort,'book'> | 'steady', reverse = false) {
  return [...rows.value].sort((a, b) => {
    const left = a.s.main_count ? a[key] : null
    const right = b.s.main_count ? b[key] : null
    if (left === null || right === null) return Number(left === null) - Number(right === null)
    return (left-right) * (reverse ? 1 : -1) || coverageCount(b.s)-coverageCount(a.s)
  })
}
const halves = computed(() => {
  const entries = order.value === 'book' ? rows.value : ordered(order.value, ascending.value)
  const half = Math.ceil(entries.length / 2)
  let split = half
  if (order.value === 'book') {
    const borders = entries.flatMap((r,i) => i && r.chapter !== entries[i-1]?.chapter ? [i] : [])
    const closest = borders.sort((a,b) => Math.abs(a-half)-Math.abs(b-half))[0]
    if (closest && Math.abs(closest-half) <= 2) split = closest
  }
  return [entries.slice(0,split), entries.slice(split)].filter(part => part.length)
})
const steady = computed(() => ordered('steady')[0])
const rise = computed(() => ordered('delta')[0])
function color(row: Row, key: 'midterm'|'final') {
  const n = row[key]
  return !row.s.main_count || n === null ? undefined : { '--density': (n === 0 ? .025 : .10+n*.009) }
}
</script>

<template>
  <section class="ce-panel ce-atlas">
    <div class="ce-head">
      <h2>全册热力图 <small>{{ profile.chapters.length }} 章 · {{ rows.length }} 节</small></h2>
      <div class="app-segmented" aria-label="小节排序" role="group">
        <button v-for="(label,key) in sorting" :key="key" type="button" :aria-pressed="order===key" @click="sort(key)">
          {{ label }}<component :is="ascending ? ArrowUp : ArrowDown" v-if="order===key && key!=='book'" :size="13" />
        </button>
      </div>
    </div>
    <div class="ce-atlas-grid">
      <div v-for="(part,i) in halves" :key="i">
        <div class="ce-heat-row ce-labels app-choice-heading">
          <button type="button" @click="sort('book')">小节</button>
          <button type="button" @click="sort('midterm')">期中</button><button type="button" @click="sort('final')">期末</button>
          <button type="button" @click="sort('delta')">变化</button><span>主考题</span>
          <button type="button" @click="sort('priority')">优先讲</button>
        </div>
        <button v-for="(row,j) in part" :key="row.s.id" type="button" class="ce-row ce-heat-row app-choice-mark"
          :class="{selected:row.s.id===selected?.id, split:order==='book' && j && part[j-1]?.chapter!==row.chapter}"
          :title="row.chapter.label+' · '+row.s.label+'\n'+(row.s.main_count ? coverageHint(row.s) : '暂无主考题')"
          @click="$emit('select',row.s)">
          <span class="ce-select"><b>{{ sectionNumber(row.s) }}</b>{{ sectionName(row.s) }}</span>
          <span v-for="stage in stages" :key="stage" :class="['ce-heat',stage,{dark:row.s.main_count && (row[stage] ?? 0)>62}]"
            :style="color(row,stage)">{{ row.s.main_count ? percent(row[stage]) : '—' }}</span>
          <span :class="['ce-delta',{up:(row.delta ?? 0)>0,down:(row.delta ?? 0)<0}]">{{ row.s.main_count ? signed(row.delta) : '—' }}</span>
          <span>{{ row.s.main_count || '—' }}</span>
          <small :class="{flagged:row.priority}">{{ row.priority === null ? '—' : row.priority+' 类' }}</small>
          <ChevronRight :size="14" />
        </button>
        <div v-if="i===halves.length-1" class="ce-insights">
          <button v-if="steady && (steady.steady ?? 0)>0" type="button" @click="$emit('select',steady.s)">
            <Target :size="15" />两次都常考 <b>{{ steady.s.label }}</b>
          </button>
          <button v-if="rise && (rise.delta ?? 0)>0" type="button" @click="$emit('select',rise.s)">
            <TrendingUp :size="15" />期末增幅最大 <b>{{ rise.s.label }}</b>
          </button>
        </div>
      </div>
    </div>
    <div class="ce-foot">
      <span>颜色越深，出卷率越高。变化单位为百分点。</span>
      <span>优先讲按本节统计，横线表示暂无可用数据。点击小节查看章节分析。</span>
    </div>
  </section>
</template>
