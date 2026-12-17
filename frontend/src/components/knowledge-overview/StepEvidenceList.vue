<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronDown, ChevronLeft, ChevronRight } from '@lucide/vue'
import type { TrainingOverview } from '../../api/training'
import { formatClassName } from '../../utils/class-label'
import AppIconButton from '../design-system/AppIconButton.vue'
import StepAttemptHistory from './StepAttemptHistory.vue'
import { stepStatus, type StepMember } from './step-trace'

const props = defineProps<{ members: StepMember[]; overview: TrainingOverview; byType?: boolean }>()
const pageSize = 6
const page = ref(0)
const pages = computed(() => Math.ceil(props.members.length / pageSize))
const rows = computed(() => props.members.slice(page.value * pageSize, (page.value + 1) * pageSize))
const expanded = ref('')
const list = ref<HTMLElement>()
watch(() => props.members, members => {
  page.value = 0
  expanded.value = members.length === 1 ? members[0]!.student.student_id : ''
}, { immediate: true })

async function move(delta: number) {
  page.value = Math.max(0, Math.min(pages.value - 1, page.value + delta))
  expanded.value = ''
  await nextTick()
  // 在明细中途翻页时，下一页也从第一位学生开始。
  const pane = list.value?.closest('.trace-overflow')
  if (pane && list.value) {
    const offset = list.value.getBoundingClientRect().top - pane.getBoundingClientRect().top
    if (offset < 0) pane.scrollTop += offset
  }
}
async function toggle(id: string) {
  expanded.value = expanded.value === id ? '' : id
  if (!expanded.value) return
  await nextTick()
  const row = list.value?.querySelector<HTMLElement>('.is-expanded')
  const pane = row?.closest('.trace-overflow')
  if (!row || !pane) return
  const top = row.getBoundingClientRect().top - pane.getBoundingClientRect().top
  const header = list.value?.querySelector('header')?.offsetHeight ?? 0
  if (top < header || top + row.offsetHeight > pane.clientHeight) pane.scrollTop += top - header
}
</script>

<template>
  <div ref="list" class="step-records">
    <header class="list-head">
      <div>
        <h4>学生作答 <span>{{ members.length }} 人</span></h4>
        <small>{{ byType ? '相关学生在各题型的记录' : '考试与已发布训练' }}</small>
      </div>
      <nav v-if="pages > 1" aria-label="学生作答分页">
        <AppIconButton label="上一页" :icon="ChevronLeft" variant="secondary" size="compact" :disabled="page === 0" @click="move(-1)" />
        <span aria-live="polite"><b>{{ page + 1 }}</b> / {{ pages }}</span>
        <AppIconButton label="下一页" :icon="ChevronRight" variant="secondary" size="compact" :disabled="page + 1 >= pages" @click="move(1)" />
      </nav>
    </header>
    <div class="columns" aria-hidden="true">
      <span>学生</span><span>步骤状态</span><span>完成</span><span>独立失分</span><span>作答</span><span>失分</span>
    </div>
    <article v-for="member in rows" :key="member.student.student_id" :class="{ 'is-expanded': expanded === member.student.student_id }">
      <button type="button" :aria-expanded="expanded === member.student.student_id" @click="toggle(member.student.student_id)">
        <strong>{{ member.student.student_name }} <small>{{ formatClassName(member.student.class_id) }}</small></strong>
        <span class="step-state" :class="member.item.status">{{ stepStatus[member.item.status] }}</span>
        <span class="stat"><span class="sr-only">完成</span>{{ member.item.events.length - member.item.losses }} 问</span>
        <span class="stat"><span class="sr-only">独立失分</span>{{ member.item.losses }} 问</span>
        <span class="stat"><span class="sr-only">作答</span>{{ member.item.activities }} 场</span>
        <span class="stat"><span class="sr-only">失分</span>{{ member.item.failed }} 场</span>
        <ChevronDown :size="15" aria-hidden="true" />
      </button>
      <StepAttemptHistory v-if="expanded === member.student.student_id" :member="member" :overview="overview" />
    </article>
  </div>
</template>

<style scoped>
.step-records { font-size: 13px; overflow-wrap: anywhere; container-type: inline-size; }
.list-head, nav { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.list-head { position: sticky; top: 0; z-index: 1; padding: 6px 0; background: var(--color-bg-surface);
  border-bottom: 1px solid var(--rule-step); }
h4 { font-size: 13px; margin: 0 0 1px; font-weight: 600; }
h4 span { margin-left: 4px; color: var(--accent-step); }
nav, small { font-size: 12px; color: var(--muted-step); font-weight: 400; }
nav span { min-width: 39px; text-align: center; white-space: nowrap; }
nav b { color: var(--color-text-primary); }
article + article { border-top: 1px solid var(--color-border-subtle); }
article button { display: grid; grid-template-columns: minmax(0,1fr) auto auto; align-items: center;
  background: transparent; border: none; box-shadow: none; cursor: pointer; text-align: left;
  font: inherit; color: inherit; gap: 7px; padding: 6px 0; width: 100%; }
article button:hover strong, .is-expanded strong, .is-expanded svg { color: var(--accent-step); }
article svg { color: var(--muted-step); justify-self: end; }
.is-expanded svg { transform: rotate(180deg); }
.columns, .stat { display: none; }
@container (min-width: 640px) {
  .columns, article button { grid-template-columns: minmax(150px, 1.6fr) 1fr repeat(4, 1fr) 20px; gap: 8px; padding: 12px 10px; }
  .columns { display: grid; color: var(--muted-step); font-size: 12px; padding-block: 8px; background: var(--color-bg-app); }
  .stat { display: block; }
  .list-head > div { display: flex; gap: 10px; align-items: baseline; }
  .is-expanded button, article button:hover { background: var(--color-bg-app); }
}
</style>
