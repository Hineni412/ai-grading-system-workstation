<script setup lang="ts">
import { X } from '@lucide/vue'
import { Radio as TRadio, Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { formatClassName, sortClassNames } from '../../utils/class-label'
import type { ResultsCenterStudent } from '../../api/results-center'
import type { SessionSummary } from '../../api/sessions'
import { personalReportsApi, type PersonalReportState } from '../../api/personal-reports'
import { useJobStore } from '../../stores/jobs'
import { emptyStudentSearch, matchesStudent, type StudentSearchFilter } from '../../utils/student-search'

const props = defineProps<{ students: ResultsCenterStudent[]; sessions: SessionSummary[]; sessionId: number; volumeLabel?: string }>()
const emit = defineEmits<{ close: []; submitted: [] }>()
const jobs = useJobStore()
const mode = ref('all')
const classes = ref<string[]>([])
const picked = ref<number[]>([])
const exams = ref<number[]>([props.sessionId])
const search = ref<StudentSearchFilter>(emptyStudentSearch)
const states = ref<Record<number, PersonalReportState[]>>({})
const loading = ref(true)
const submitting = ref(false)
const error = ref('')
const controller = new AbortController()
const classNames = computed(() => sortClassNames(props.students.map(s => s.class_name || '未分班')))
const allClassesSelected = computed(() => classNames.value.length > 0 && classNames.value.every(name => classes.value.includes(name)))
const someClassesSelected = computed(() => !allClassesSelected.value && classNames.value.some(name => classes.value.includes(name)))
const selected = computed(() => props.students.filter(s => mode.value === 'all' ||
  (mode.value === 'class' ? classes.value.includes(s.class_name || '未分班') : picked.value.includes(s.student_id))))
const groups = computed(() => classNames.value.map(name => ({ name,
  students: props.students.filter(s => (s.class_name || '未分班') === name && matchesStudent(s, search.value)) })).filter(g => g.students.length))
const chosenExams = computed(() => props.sessions.filter(s => exams.value.includes(s.id)))
const available = (sid: number) => selected.value.filter(s => states.value[sid]?.some(item =>
  item.student_id === s.student_id && ['current', 'stale', 'old_prompt'].includes(item.status))).length
const missingCount = computed(() => exams.value.reduce((sum, sid) => sum + selected.value.length - available(sid), 0))
const scopeLabel = computed(() => mode.value === 'all' ? `全部_${selected.value.length}人`
  : mode.value === 'class' ? `${classes.value.join('、')}_${selected.value.length}人` : `指定${selected.value.length}人`)
const filename = computed(() => selected.value.length === 1 && chosenExams.value.length === 1 && available(chosenExams.value[0]!.id) === 1
  ? `${selected.value[0]!.student_code || selected.value[0]!.student_id}_${selected.value[0]!.student_name}_${chosenExams.value[0]!.name}_个人报告.html`
  : chosenExams.value.length === 1 ? `${chosenExams.value[0]!.name}_个人报告_${scopeLabel.value}.zip`
    : `${props.volumeLabel || '本学期'}_个人报告_${exams.value.length}场_${selected.value.length}人.zip`)
function toggleClass(group: {students: ResultsCenterStudent[]}) {
  const ids = group.students.map(s => s.student_id)
  const all = ids.every(id => picked.value.includes(id))
  picked.value = all ? picked.value.filter(id => !ids.includes(id)) : [...new Set([...picked.value, ...ids])]
}
async function submit() {
  if (!selected.value.length || !exams.value.length || submitting.value || loading.value) return
  submitting.value = true
  try {
    const job = await personalReportsApi.bundle(exams.value, selected.value.map(s => s.student_id), scopeLabel.value)
    await jobs.track(job)
    emit('submitted')
  } catch { error.value = '导出请求未能提交，请稍后重试。' }
  finally { submitting.value = false }
}
onMounted(async () => {
  const results = await Promise.allSettled(props.sessions.map(async session => {
    const value = await personalReportsApi.states(session.id, controller.signal)
    if (!controller.signal.aborted) states.value[session.id] = value
  }))
  if (!controller.signal.aborted) {
    if (results.some(r => r.status === 'rejected')) error.value = '部分考试的报告状态无法读取，请关闭后重试。'
    loading.value = false
  }
})
onBeforeUnmount(() => {
  controller.abort()
})
</script>

<template>
  <AppDialog
    open
    title="批量导出个人报告"
    width="wide"
    @update:open="emit('close')"
  >
    <form class="personal-export-dialog" @submit.prevent="submit">
      <fieldset><legend>学生范围</legend>
        <TRadio :checked="mode === 'all'" @change="mode = 'all'" value="all"> 全部学生（{{ students.length }} 人）</TRadio>
        <TRadio :checked="mode === 'class'" @change="mode = 'class'" value="class"> 按班级</TRadio>
        <TRadio :checked="mode === 'pick'" @change="mode = 'pick'" value="pick"> 指定学生</TRadio>
        <div v-if="mode === 'class'" class="pe-classes app-class-checkboxes" role="group" aria-label="导出班级（可多选）">
          <span class="app-class-checkboxes__label">班级（可多选）</span>
          <TCheckbox :checked="allClassesSelected" :indeterminate="someClassesSelected" :disabled="!classNames.length"
            @change="checked => classes = checked ? [...classNames] : []">全选</TCheckbox>
          <TCheckbox v-for="name in classNames" :key="name" :checked="classes.includes(name)"
            @change="checked => classes = checked ? [...classes, name] : classes.filter(value => value !== name)"
            :value="name">{{ formatClassName(name) }}</TCheckbox>
        </div>
        <div v-if="mode === 'pick'" class="pe-pick">
          <div class="pe-pick-toolbar">
            <StudentSearchInput v-model="search" class="pe-student-search" label="搜索学生" :students="students" />
            <div class="app-selected-strip pe-chips">
              <button v-for="s in students.filter(s => picked.includes(s.student_id))" :key="s.student_id" type="button"
                :aria-label="`移除 ${s.student_name}`" @click="picked = picked.filter(id => id !== s.student_id)">
                {{ s.student_name }} <X :size="14" aria-hidden="true" />
              </button>
            </div>
          </div>
          <div class="pe-list"><div v-for="group in groups" :key="group.name"><div class="pe-group"><b>{{ formatClassName(group.name) }}（{{ group.students.length }} 人）</b><AppButton type="button" variant="ghost" size="small" @click="toggleClass(group)">全选 / 取消本班</AppButton></div>
            <TCheckbox v-for="s in group.students" :key="s.student_id" :checked="picked.includes(s.student_id)" @change="checked => picked = checked ? [...picked, s.student_id] : picked.filter(value => value !== s.student_id)" :value="s.student_id"> {{ s.student_name }} <span>{{ s.student_code }}</span></TCheckbox>
          </div></div>
        </div>
      </fieldset>
      <fieldset><legend>考试（可多选）</legend><div class="pe-exams">
        <TCheckbox v-for="session in sessions" :key="session.id" :checked="exams.includes(session.id)" @change="checked => exams = checked ? [...exams, session.id] : exams.filter(value => value !== session.id)" :value="session.id"> {{ session.name }}{{ session.id === sessionId ? '（本场）' : '' }}<span>{{ states[session.id] ? `可导出 ${available(session.id)} 人` : '读取中…' }}</span></TCheckbox>
      </div></fieldset>
      <fieldset><legend>格式</legend><p>每人一份 HTML，多人打包为 ZIP。</p></fieldset>
      <div class="pe-summary" aria-live="polite">将导出 <b>{{ selected.length }} 人 × {{ exams.length }} 场</b>，其中 {{ loading ? '…' : missingCount }} 份未生成或不可生成，不导出，会列入清单。</div>
      <p class="pe-filename">文件名：{{ filename }}</p>
      <p v-if="error" role="alert" class="pe-error">{{ error }}</p>
      <footer>
        <AppButton type="button" variant="secondary" @click="emit('close')">取消</AppButton>
        <AppButton variant="primary" type="submit" :disabled="!selected.length || !exams.length || loading || !!error"
          :loading="submitting" loading-label="正在提交导出任务">确认导出</AppButton>
      </footer>
    </form>
  </AppDialog>
</template>

<style scoped>
.personal-export-dialog{font-size:var(--font-size-body)}
fieldset{border:0;border-top:1px solid var(--color-border-default);padding:16px 0;margin:0}legend{float:left;width:100%;font-weight:var(--font-weight-semibold);margin-bottom:12px}label{display:inline-flex;gap:5px;align-items:center;margin:0 20px 10px 0}input{accent-color:var(--color-accent)}.pe-classes{clear:both;padding-top:8px}.pe-pick{clear:both}.pe-list{max-height:200px;overflow:auto;border:1px solid var(--color-border-default);border-radius:6px}.pe-list label{margin:6px 10px;width:calc(50% - 20px);font-size:var(--font-size-dense)}.pe-list label span{color:var(--color-text-muted)}.pe-group{display:flex;justify-content:space-between;padding:6px 10px;background:var(--color-bg-subtle);font-size:var(--font-size-caption)}.pe-exams{clear:both;display:flex;flex-direction:column}.pe-exams label{display:flex;margin-right:0}.pe-exams span{margin-left:auto;font-size:var(--font-size-caption);color:var(--color-text-secondary)}.pe-summary{background:var(--color-bg-subtle);border-radius:6px;padding:12px;font-size:var(--font-size-dense)}.pe-filename{font-size:var(--font-size-caption);color:var(--color-text-muted);overflow-wrap:anywhere}.pe-error{color:var(--color-danger)}footer{display:flex;align-items:center;justify-content:flex-end;gap:10px;padding-top:12px}

.pe-pick-toolbar {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-2);
}
.pe-student-search { width: min(16rem, 45%); }
.pe-chips { flex: 1; }
.pe-chips button {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  block-size: var(--space-6);
  padding-inline: var(--space-2);
  border-radius: var(--radius-tag);
  background: var(--color-bg-subtle);
  font-size: var(--font-size-caption);
}
</style>
