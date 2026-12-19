<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronRight } from '@lucide/vue'
import { fetchResultsCenter } from '../../api/results-center'
import { fetchWorkbenchFindings } from '../../api/workbench'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { classDisplayLabel } from '../results-center/results-overview'
import { followGroups, highlights, questionLabel, reportFor } from '../workbench/workbench-report'

const props = defineProps<{ session: number }>()
const route = useRoute()
const router = useRouter()
const retry = ref(0)
const loading = ref(false)
const error = ref(false)
const report = shallowRef<{ title: string; cause: string; groups: ReturnType<typeof followGroups> }>()
const group = computed(() => report.value?.groups.find(g => g.key === route.query.group) ?? report.value?.groups[0])
watch([() => props.session, retry], async ([id], _, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  report.value = undefined
  error.value = false
  loading.value = true
  try {
    const [scores, findings] = await Promise.all([
      fetchResultsCenter(id, controller.signal), fetchWorkbenchFindings(id, true, controller.signal),
    ])
    if (controller.signal.aborted) return
    const data = highlights(findings, reportFor(scores))
    if (data.follow) report.value = {
      title: scores.session_name + ' · 第 ' + data.follow.questions.map(questionLabel).join('、') + ' 题',
      cause: data.follow.title, groups: followGroups(data, findings.follow),
    }
  } catch {
    if (!controller.signal.aborted) error.value = true
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <section class="follow-list" aria-label="上次讲评跟进">
    <header>
      <h2>上次讲评跟进</h2><span>{{ report?.title }}</span>
      <AppButton variant="ghost" @click="router.push('/training/papers')">全部训练卷<ChevronRight :size="15" /></AppButton>
    </header>
    <StatePanel v-if="loading" kind="loading" title="正在读取跟进名单" />
    <StatePanel v-else-if="error" kind="error" title="跟进名单暂时无法读取" retry-label="重试" @retry="retry++" />
    <StatePanel v-else-if="!report" kind="empty" title="这场考试暂无可跟进的错因" />
    <template v-else>
      <strong>{{ report.cause }}</strong>
      <div class="groups">
        <AppButton v-for="g in report.groups" :key="g.key" size="small" :aria-pressed="group === g"
          :variant="group === g ? 'primary' : 'secondary'" @click="router.replace({ query: { ...route.query, group: g.key } })">
          {{ g.label }} {{ g.members.length }} 人
        </AppButton>
        <span>仅看同一步骤的最新已发布训练判定</span>
      </div>
      <div v-if="group?.members.length" :key="group.key" class="roster">
        <table :aria-label="group.label">
          <thead><tr><th>班级</th><th>姓名</th><th>学号</th><th>最近判定日期</th></tr></thead>
          <tbody><tr v-for="p in group.members" :key="p.id">
            <td>{{ classDisplayLabel(p.student.class_name ?? '') }}</td><td>{{ p.student.student_name }}</td>
            <td>{{ p.student.student_code || '—' }}</td><td>{{ p.date || '—' }}</td>
          </tr></tbody>
        </table>
      </div>
      <StatePanel v-else compact kind="empty" title="这一组没有学生" />
    </template>
  </section>
</template>

<style scoped>
.follow-list { display:flex; flex-direction:column; gap:var(--space-3); min-height:0; padding:var(--space-4); border:1px solid var(--color-border-default); border-radius:var(--radius-panel); background:var(--color-bg-surface); }
header,.groups { display:flex; gap:var(--space-2); align-items:center; }
header button { margin-left:auto; }
h2 { margin:0; font-size:18px; }
span { color:var(--color-text-secondary); font-size:13px; }
.roster { overflow:auto; }
table { width:100%; border-spacing:0; text-align:left; font-variant-numeric:tabular-nums; }
th,td { padding:10px 12px; border-bottom:1px solid var(--color-border-subtle); }
th { position:sticky; top:0; background:var(--color-bg-subtle); color:var(--color-text-secondary); }
</style>
