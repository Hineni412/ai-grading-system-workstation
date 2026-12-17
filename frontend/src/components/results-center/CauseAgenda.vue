<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUp, ArrowDown, X, Presentation, NotebookPen } from '@lucide/vue'
import AppDialog from '../design-system/AppDialog.vue'
import { coverage, questions, unique, type Case, type Choice } from './cause-workspace'
import CauseAttempt from './CauseAttempt.vue'

const props = defineProps<{ total: number; group: string }>()
const picks = defineModel<Choice[]>('picks', { required: true })
const opened = defineModel<boolean>('opened', { required: true })
const preview = defineModel<boolean>('preview', { required: true })
const emit = defineEmits<{ locate: [item: Case] }>()
const stats = computed(() => coverage(picks.value))
const totalCovered = computed(() => stats.value.at(-1)?.total || 0)
const active = ref('')
function shift(i: number, offset: number) {
  const next = [...picks.value]
  next.splice(i + offset, 0, ...next.splice(i, 1))
  picks.value = next
}
function toggle(i: number, q: string) {
  const item = picks.value[i]!
  const selected = item.selected.includes(q) ? item.selected.filter(s => s !== q) : [...item.selected, q]
  if (selected.length) picks.value = picks.value.map((p, idx) => idx === i ? { ...p, selected } : p)
}
function locate(item: Case) {
  active.value = item.id
  opened.value = false
  emit('locate', item)
}
</script>

<template>
  <div v-if="picks.length" class="c4-line c4-dock">
    <button @click="opened = !opened"><NotebookPen :size="17" /> 讲评清单 <b>{{ picks.length }}</b></button>
    <button v-for="p in picks.slice(0, 3)" :key="p.item.id" class="c4-chip" :aria-pressed="active === p.item.id" @click="locate(p.item)">{{ p.item.title }}</button>
    <button v-if="picks.length > 3" @click="opened = true">+{{ picks.length - 3 }}</button>
    <span class="push">覆盖 <b>{{ totalCovered }} / {{ props.total }}</b> 人</span>
    <button class="c4-btn" @click="opened = !opened">{{ opened ? '收起' : '调整' }}清单</button>
    <button class="c4-btn primary" @click="preview = true"><Presentation :size="16" /> 预览讲评</button>
  </div>
  <aside v-if="opened" class="c4-plan">
    <div class="c4-line"><h3>{{ group || '全部班级' }} · 讲评清单</h3><button class="push" aria-label="收起清单" @click="opened = false"><X :size="18" /></button></div>
    <p v-if="!picks.length">点击具体错法右侧的加号，选择本场要讲的小问。</p>
    <template v-else>
      <p class="c4-soft">点题号调整选题，按顺序计算新增覆盖人数。</p>
      <article v-for="(p, i) in stats" :key="p.item.id">
        <div class="c4-line">
          <button class="c4-link" @click="locate(p.item)">{{ i + 1 }}　{{ p.item.title }}</button>
          <button class="push" :disabled="!i" aria-label="上移" @click="shift(i, -1)"><ArrowUp :size="15" /></button>
          <button :disabled="i === stats.length - 1" aria-label="下移" @click="shift(i, 1)"><ArrowDown :size="15" /></button>
          <button aria-label="移除" @click="picks = picks.filter(other => other.item.id !== p.item.id)"><X :size="15" /></button>
        </div>
        <div class="c4-line c4-wrap">
          <button v-for="q in questions(p.item.events)" :key="q" class="c4-chip" :aria-pressed="p.selected.includes(q)"
            :disabled="p.selected.length === 1 && p.selected.includes(q)" @click="toggle(i, q)">{{ q }}</button>
          <small class="push">{{ p.ids.length }} 人 · <b class="good">新增 {{ p.extra }} 人</b></small>
        </div>
      </article>
      <small>只统计勾选小问，每人计一次。刷新后清空。</small>
    </template>
  </aside>
  <AppDialog :open="preview" title="讲评预览" layout="fullscreen" @update:open="preview = $event">
    <div class="c4 c4-private">
      <div class="c4-line">{{ group || '全部班级' }} · {{ stats.length }} 项错法 · {{ unique(stats.flatMap(p => p.selected)).length }} 道小问
        <b class="good push">覆盖 {{ totalCovered }} 人</b></div>
      <article v-for="(p, i) in stats" :key="p.item.id" class="c4-lesson">
        <h3>{{ i + 1 }}　{{ p.item.pattern || [p.item.name, p.item.kind].filter(Boolean).join(' · ') }}</h3>
        <small>{{ p.selected.length === 1 ? '匿名作答示例' : p.shared ? '同一学生的跨题作答' : '分题作答示例，来自不同学生' }}</small>
        <CauseAttempt v-for="e in p.examples" :key="e.q" :item="e" current anonymous />
        <p v-if="p.item.pattern" class="c4-found">讲评提示　先对照参考写法，再找出“{{ p.item.pattern }}”发生在哪一步。</p>
      </article>
      <small>仅预览匿名示例，不创建正式讲稿。</small>
    </div>
  </AppDialog>
</template>
