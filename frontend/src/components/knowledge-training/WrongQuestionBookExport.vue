<script setup lang="ts">
import { computed } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import { vSelectInput } from '../../lib/utils'
import StatePanel from '../design-system/StatePanel.vue'
import { useWrongQuestionBookExport } from '../../features/training/wrong-question-book-export'
const props = defineProps<{ studentIds: string[]; volumeId: string; scopeKeys: string[]; valid: boolean; blockedReason?: string }>()
const sessionIds = defineModel<number[] | null>('sessionIds', { default: null })
const jobId = defineModel<number | null>('jobId', { default: null })
const format = defineModel<'pdf' | 'docx'>('format', { default: 'docx' })
const includeSourceLabel = defineModel<boolean>('includeSourceLabel', { default: true })
const includeAnswerSpace = defineModel<boolean>('includeAnswerSpace', { default: true })
const filterCurrentNeeds = defineModel<boolean>('filterCurrentNeeds', { default: true })
const { preview, loading, submitting, downloading, downloaded, message, job, jobs, busy, result,
  missing, emptyStudents, failedStudents, canSelect, refreshJob, loadPreview, submit, download, reset } = useWrongQuestionBookExport(
    () => ({ studentIds: props.studentIds, volumeId: props.volumeId, scopeKeys: props.scopeKeys }), sessionIds, includeSourceLabel, includeAnswerSpace, jobId, format, filterCurrentNeeds)
const filterStats = computed(() => job.value?.status === 'succeeded' ? result.value : preview.value)
const previewError = computed(() => canSelect.value && !preview.value && !loading.value && props.valid && message.value)
const exportLabel = computed(() => {
  const type = format.value === 'pdf' ? 'PDF' : 'Word'
  const count = preview.value ? preview.value.students.length - preview.value.empty_students.length : 0
  if (props.studentIds.length === 1) return `导出错题本（${type}）`
  return count > 0 && !loading.value ? `导出错题本（${count} 份 ${type} · ZIP）` : '导出错题本'
})
const filteredItems = computed(() => {
  const items = filterStats.value?.filtered_items
  return Array.isArray(items) ? items as Array<{ student_id: number; student_name: string; bank_question_id: number; part_id: string; part_label: string; reason: string; source_label: string }> : []
})
</script>
<template>
  <div class="wrong-book-export">
    <template v-if="canSelect">
      <fieldset v-if="preview" class="wrong-book-exams" :disabled="!valid"><legend>本学期考试</legend>
        <TCheckbox v-for="exam in preview?.sessions ?? []" :key="exam.session_id" :checked="(sessionIds ?? []).includes(exam.session_id)" @change="checked => sessionIds = checked ? [...(sessionIds ?? []), exam.session_id] : (sessionIds ?? []).filter(value => value !== exam.session_id)" :value="exam.session_id" :disabled="!valid"><span>{{ exam.session_name }}<small>已选学生错题 {{ preview?.session_wrong_counts[String(exam.session_id)] ?? 0 }} 道</small></span></TCheckbox>
        <p v-if="preview && !preview.sessions.length">当前学期没有所选学生的考试成绩。</p>
      </fieldset>
      <div class="wrong-book-options">
        <label class="wrong-book-format">导出格式<AppSelect v-select-input v-model="format" aria-label="错题本导出格式" :options="[{ value: 'pdf', label: 'PDF（发给家长）' }, { value: 'docx', label: 'Word（可编辑）' }]" /></label>
        <div class="wrong-book-filter">
          <TCheckbox v-model="filterCurrentNeeds">精简为当前需要巩固的题目</TCheckbox>
          <AppHelpTooltip label="错题本精简规则"><p>独立计算题按小问裁切；综合题保留完整材料与前问，并标明本次重做项。取消勾选可导出完整错题范围。</p></AppHelpTooltip>
        </div>
        <TCheckbox v-model="includeSourceLabel">每题标注来源（考试 · 题号）</TCheckbox>
        <TCheckbox v-model="includeAnswerSpace">每题后留作答空白</TCheckbox>
      </div>
      <p v-if="filterCurrentNeeds">跳过已学会、明显过难的小问，同类任务保留代表题。</p>
      <StatePanel v-if="loading" compact kind="loading" title="正在统计错题…" />
      <p v-else-if="preview && valid" class="wrong-book-summary" role="status">
        <template v-if="!sessionIds?.length && preview.sessions.length">请至少选择一场考试。</template>
        <template v-else-if="preview.sessions.length">
          <template v-if="preview.question_count">{{ preview.students.length }} 人 · 可导出 {{ preview.question_count }} 道错题</template>
          <template v-else>当前范围没有可导出的错题，可调整考试或训练范围。</template>
          <span v-if="preview.missing_items.length"> · 缺题库原题 {{ preview.missing_items.length }} 道</span>
          <span v-if="preview.empty_students.length"> · {{ preview.empty_students.length }} 人本次不生成</span>
          <span v-if="scopeKeys.length && preview.out_of_scope_count"> · 不在所选章节 {{ preview.out_of_scope_count }} 道</span>
        </template>
      </p>
    </template>
    <p v-if="filterStats?.filter_pending" role="status">学情筛选摘要正在更新，本次先保留尚未核对的原题。</p>
    <p v-if="filterStats && (filterStats.learned_part_count || filterStats.too_hard_part_count || filterStats.similar_part_count)">本次不安排重做：已学会 {{ filterStats.learned_part_count || 0 }} 题/小问 · 当前难度过高 {{ filterStats.too_hard_part_count || 0 }} 题/小问 · 同类任务 {{ filterStats.similar_part_count || 0 }} 题/小问</p>
    <p v-if="filterStats?.unchecked_question_count">资料或小问边界待核对，保留 {{ filterStats.unchecked_question_count }} 个原题题位。</p>
    <details v-if="filteredItems.length"><summary>查看本次不安排重做的原因（{{ filteredItems.length }} 题/小问）</summary><ul><li v-for="item in filteredItems" :key="`${item.student_id}:${item.bank_question_id}:${item.part_id}`">{{ item.student_name }} · {{ item.source_label }} · {{ item.part_label }}：{{ item.reason }}</li></ul></details>
    <div v-if="jobId !== null" aria-live="polite">
      <template v-if="job"><template v-if="busy"><p>{{ job.detail || '正在生成错题本…' }}</p><progress :value="job.progress" max="1" /></template><p v-else-if="job.status === 'succeeded'">已完成 · {{ result.question_count || 0 }} 道错题</p><p v-else>本次导出未完成，请重新选择后导出。</p><p v-if="job.status === 'succeeded' && result.question_count && !result.download_url && !downloaded">下载文件已清理，如需再次下载，请重新选择导出。</p></template>
      <p v-else-if="busy">正在读取导出任务…</p><p v-if="jobs.syncErrors[jobId] || (!job && !busy)">任务状态暂时无法更新。<AppButton @click="refreshJob()">查询任务</AppButton></p>
    </div>
    <details v-if="missing.length"><summary>缺少题库原题（{{ missing.length }} 道）</summary><ul><li v-for="(item, index) in missing" :key="index">{{ item.student_name }} · {{ item.session_name }} · {{ item.question_id }}</li></ul></details>
    <details v-if="emptyStudents.length"><summary>未生成学生（{{ emptyStudents.length }} 人）</summary><ul><li v-for="(item, index) in emptyStudents" :key="index">{{ item.student_name }} · {{ item.reason }}</li></ul></details>
    <p v-for="(item, index) in failedStudents" :key="index" role="alert">失败：{{ item.student_name }}（{{ item.reason }}）</p>
    <StatePanel v-if="previewError" kind="error" compact :title="message" retry-label="重新加载" @retry="loadPreview" />
    <p v-else-if="message" role="alert">{{ message }}</p>
    <p v-if="downloaded" role="status">下载已完成，本机临时导出文件已清除。</p>
    <StatePanel v-if="!valid" kind="empty" compact :title="blockedReason || '当前不可导出'" />
    <footer>
      <AppButton v-if="canSelect" variant="primary" :disabled="!valid || loading || !sessionIds?.length || !preview?.question_count"
        :loading="submitting" loading-label="正在提交导出任务" @click="submit">{{ exportLabel }}</AppButton>
      <AppButton v-if="job?.status === 'succeeded' && result.download_url && !downloaded" variant="primary" :loading="downloading" @click="download">下载{{ String(result.filename).endsWith('.zip') ? '全部错题本' : '错题本' }}</AppButton><AppButton v-if="jobId !== null && !busy" :disabled="downloading" @click="reset">重新选择导出</AppButton>
    </footer>
  </div>
</template>
<style scoped>
.wrong-book-export{font-size:var(--font-size-dense)}fieldset{margin:0;padding:0;border:0}legend{font-weight:var(--font-weight-semibold);margin-bottom:var(--space-2)}.wrong-book-exams label{display:flex;align-items:start;gap:var(--space-2);padding:var(--space-2) 0}.wrong-book-exams span{display:grid;gap:3px}.wrong-book-exams small{font-size:var(--font-size-caption);color:var(--color-text-muted)}.wrong-book-options{display:grid;gap:var(--space-3);margin:var(--space-4) 0}.wrong-book-options label{display:flex;align-items:center;gap:var(--space-2)}input{accent-color:var(--color-accent)}p{line-height:1.7;font-size:var(--font-size-caption);color:var(--color-text-secondary)}.wrong-book-summary{padding:var(--space-3);background:var(--color-bg-subtle);border-radius:var(--radius-control)}details{margin:var(--space-3) 0;font-size:var(--font-size-caption)}summary{cursor:pointer}ul{padding-left:var(--space-4);line-height:1.8}progress{width:100%}footer{display:grid;gap:var(--space-2);margin-top:var(--space-4)}
.wrong-book-summary:empty{display:none}
.wrong-book-export{min-width:0;overflow-wrap:anywhere}
.wrong-book-format :deep(.app-select){width:200px}
.wrong-book-filter{display:flex;align-items:center;gap:var(--space-2)}
</style>
