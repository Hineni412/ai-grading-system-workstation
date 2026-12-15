<script setup lang="ts">
import { computed } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import { formatScore } from '../../lib/format'
import { classDisplayLabel } from '../results-center/results-overview'
import { questionLabel, type ExamReport } from './workbench-report'

const props = defineProps<{ report: ExamReport; name: string }>()
const selection = defineModel<{ band?: number; question?: number } | null>({ required: true })
const emit = defineEmits<{ open: [path: string] }>()
const band = computed(() => props.report.bands[selection.value?.band ?? -1])
const q = computed(() => props.report.questions[selection.value?.question ?? -1])
const title = computed(() => band.value ? band.value.label + ' · ' + band.value.count + ' 人'
  : q.value ? '第 ' + questionLabel(q.value.questionId) + ' 题 · 得分率 ' + ((q.value.rate ?? 0) * 100).toFixed(1) + '%' : '成绩分布')
</script>
<template>
  <AppDialog :open="!!selection" :title="title" :description="name + ' · ' + report.summary.completeCount + ' 人有完整成绩'"
    @update:open="!$event && (selection = null)">
    <template v-if="band">
      <div class="band-options">
        <AppButton v-for="(b, i) in report.bands" :key="b.id" :variant="b === band ? 'primary' : 'secondary'"
          size="small" @click="selection = { band: i }">{{ b.label }}</AppButton>
      </div>
      <p>得分占满分的比例 {{ band.range }}，占参考学生的 {{ (band.count / report.summary.completeCount * 100).toFixed(1) }}%</p>
      <ul v-if="band.count" class="roster">
        <li v-for="s in band.students" :key="s.student_id">
          <span>{{ classDisplayLabel(s.class_name ?? '') }} · {{ s.student_name }} {{ s.student_code }}</span>
          <b>{{ formatScore(s.current_score) }} 分</b>
        </li>
      </ul>
      <p v-else>这个分数段没有学生。</p>
    </template>
    <template v-if="q">
      <p>{{ q.combinedGroup ? '合并给分' : '本题' }}满分 {{ formatScore(q.max) }} 分，统计 {{ q.structure.resolved }} 人。</p>
      <div class="matrix">
        <span>满分<b>{{ q.structure.full }} 人</b></span>
        <span>部分得分<b>{{ q.structure.partial }} 人</b></span>
        <span>零分<b>{{ q.structure.zero }} 人</b></span>
      </div>
      <p>得分率按本题实得分之和除以对应满分之和计算。</p>
    </template>
    <template #footer>
      <AppButton v-if="q && !q.combinedGroup" variant="primary"
        @click="emit('open', '/results?tab=analysis&question=' + encodeURIComponent(q.questionId))">查看本题分析</AppButton>
      <AppButton v-else @click="emit('open', '/results')">查看成绩中心</AppButton>
    </template>
  </AppDialog>
</template>
<style scoped>
.band-options, .matrix, .roster li { display:flex; gap:8px; flex-wrap:wrap; }
.roster { list-style:none; padding:0; }
.roster li { padding:9px 0; justify-content:space-between; border-bottom:1px solid var(--color-border-subtle); }
.roster span { overflow-wrap:anywhere; }
.matrix span { flex:1; background:var(--color-bg-subtle); padding:14px; border-radius:10px; }
.matrix b { display:block; font-size:20px; margin-top:6px; }
p { margin:14px 0; color:var(--color-text-secondary); }
</style>
