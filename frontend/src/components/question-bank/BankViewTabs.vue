<script setup lang="ts">
import { Tabs, TabPanel } from 'tdesign-vue-next'
import { ChartColumnIncreasing, Files, GraduationCap, ListTodo, Tags, Sparkles } from '@lucide/vue'
import { useRouter } from 'vue-router'

const items = [
  { key: 'exam', label: '章节考情', icon: ChartColumnIncreasing },
  { key: 'entrance', label: '中考考情', icon: GraduationCap },
  { key: 'tag', label: '按标签', icon: Tags },
  { key: 'paper', label: '按试卷', icon: Files },
  { key: 'generate', label: '生题白板', icon: Sparkles },
  { key: 'todo', label: '处理结果', icon: ListTodo },
] as const
type Tab = typeof items[number]['key']
const props = defineProps<{ tab: Tab; todoHint?: string; todoCount?: number | null }>()
const emit = defineEmits<{ select: [value: Exclude<Tab, 'generate'>] }>()
const router = useRouter()
function select(next: Tab) {
  if (next === props.tab) return
  if (next === 'generate') void router.push('/question-generation')
  else if (props.tab === 'generate') void router.push({ path: '/question-bank', query: { tab: next } })
  else emit('select', next)
}
</script>
<template>
  <Tabs :value="tab" class="qb-view-tabs" aria-label="题库视图" @change="select($event as Tab)">
    <TabPanel v-for="item in items" :key="item.key" :value="item.key">
      <template #label>
        <button type="button" class="qb-view-tab" :aria-current="tab === item.key ? 'page' : undefined"
          :title="item.key === 'todo' ? todoHint : undefined" @click.stop="select(item.key)">
          <component :is="item.icon" :size="15" :stroke-width="2" aria-hidden="true" />
          <span>{{ item.label }}</span>
          <span v-if="item.key === 'todo' && todoCount" class="qb-todo-tab-count" :aria-label="todoHint">{{ todoCount > 99 ? '99+' : todoCount }}</span>
        </button>
      </template>
    </TabPanel>
  </Tabs>
</template>
