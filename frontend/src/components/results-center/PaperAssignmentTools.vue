<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { paperAssignmentsApi, type PaperAssignments, type UnclaimedPaper } from '../../api/paper-assignment'
import { fetchScanStudentOptions, type ScanStudentMatchOption } from '../../api/scan-grading'
import type { ResultsCenterStudent } from '../../api/results-center'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'

const props = defineProps<{ sessionId: number }>()
const emit = defineEmits<{ changed: [] }>()
const assignments = ref<PaperAssignments | null>(null)
const student = ref<ResultsCenterStudent | null>(null)
const students = ref<ScanStudentMatchOption[]>([])
const paper = ref<UnclaimedPaper | null>(null)
const claimStudentId = ref<number>()
const open = ref(false)
const mode = ref<'unlink' | 'pending'>('pending')
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const side = ref<'front' | 'back'>('front')
let detailRequest = 0
const unclaimed = computed(() => assignments.value?.papers.filter(row => row.student_id === null) ?? [])
const source = computed(() => assignments.value?.papers.find(row => row.student_id === student.value?.student_id))
const candidates = computed(() => students.value.filter(candidate => !assignments.value?.papers.some(row => row.student_id === candidate.id)))
const pageUrl = computed(() => paper.value ? `/api/sessions/${props.sessionId}/papers/${paper.value.paper_id}/unclaimed/pages/${side.value}` : '')

async function reload(): Promise<void> {
  const sessionId = props.sessionId
  const data = await paperAssignmentsApi.list(sessionId)
  if (sessionId === props.sessionId) assignments.value = data
}
watch(() => props.sessionId, () => {
  open.value = false
  assignments.value = null
  paper.value = null
  notice.value = ''
  error.value = ''
  detailRequest++
  void reload().catch(() => { error.value = '答卷对应暂时无法读取，请重试。' })
}, { immediate: true })

async function openUnlink(value: ResultsCenterStudent): Promise<void> {
  mode.value = 'unlink'
  student.value = value
  error.value = ''
  open.value = true
  loading.value = true
  try {
    await reload()
    if (!source.value?.result_id) error.value = '该学生没有可解除关联的已批改答卷，请刷新成绩。'
  } catch { error.value = '答卷对应暂时无法读取，请关闭后重试。' }
  finally { loading.value = false }
}
defineExpose({ openUnlink })

async function selectPaper(paperId: number): Promise<void> {
  const request = ++detailRequest
  paper.value = null
  claimStudentId.value = undefined
  error.value = ''
  loading.value = true
  try {
    const data = await paperAssignmentsApi.detail(props.sessionId, paperId)
    if (request !== detailRequest) return
    paper.value = data
    side.value = data.front_available ? 'front' : 'back'
  } catch (cause) {
    if (request === detailRequest) error.value = cause instanceof Error ? cause.message : '保留的批改资料无法读取。'
  } finally { if (request === detailRequest) loading.value = false }
}
async function openPending(): Promise<void> {
  mode.value = 'pending'
  open.value = true
  error.value = ''
  loading.value = true
  try {
    await reload()
    students.value = await fetchScanStudentOptions(props.sessionId)
    if (unclaimed.value[0]) await selectPaper(unclaimed.value[0].paper_id)
    else paper.value = null
  } catch { error.value = '待认领答卷暂时无法读取，请关闭后重试。' }
  finally { loading.value = false }
}
async function save(action: 'unlink' | 'claim'): Promise<void> {
  const paperId = action === 'unlink' ? source.value?.paper_id : paper.value?.paper_id
  const studentId = action === 'unlink' ? student.value?.student_id : claimStudentId.value
  const revision = action === 'unlink' ? assignments.value?.revision : paper.value?.revision
  if (!paperId || !studentId || revision === undefined || busy.value) return
  const sessionId = props.sessionId
  busy.value = true
  error.value = ''
  try {
    await paperAssignmentsApi.change(sessionId, paperId, studentId, revision, action)
    if (sessionId !== props.sessionId) return
    open.value = false
    notice.value = action === 'unlink' ? '已解除关联。原学生本场记为缺考，原卷与批改结果已保留待认领。' : '已认领答卷并沿用原批改结果，没有调用模型。'
    emit('changed')
    await reload()
  } catch (cause) {
    if (sessionId === props.sessionId) error.value = cause instanceof Error ? cause.message : '保存未完成，请刷新核对。'
  } finally { busy.value = false }
}
</script>

<template>
  <div v-if="unclaimed.length || notice || (error && !open)" class="paper-assignment-tools">
    <AppButton v-if="unclaimed.length" variant="ghost" size="small" @click="openPending">待认领答卷 · {{ unclaimed.length }} 份</AppButton>
    <span v-if="notice" role="status">{{ notice }}</span>
    <span v-if="error && !open" role="alert">{{ error }}</span>
  </div>
  <AppDialog :open="open" :title="mode === 'unlink' ? '解除错误的学生关联' : '待认领答卷'" :width="mode === 'pending' ? 'wide' : 'default'" :dismissible="!busy" @update:open="open = $event">
    <StatePanel v-if="loading" kind="loading" title="正在读取答卷资料…" />
    <template v-else-if="mode === 'unlink' && student">
      <p><strong>{{ student.student_name }}</strong> · {{ student.student_code }} · 当前 {{ student.current_score }} / {{ student.max_score }} 分</p>
      <p>确认后，该学生本场记为缺考。这份卷的成绩、排名、错因和学情证据不再归给该学生，已保存的错误个人报告停止使用。</p>
      <p>原卷、逐题批改和教师确认分会完整保留待认领。其他考试记录保持原样。</p>
      <p>系统先自动备份。保存失败时保留原有归属，不调用模型。</p>
    </template>
    <template v-else-if="mode === 'pending'">
      <StatePanel v-if="!unclaimed.length" kind="empty" title="没有待认领答卷" />
      <div v-else class="paper-assignment-workspace">
        <nav aria-label="待认领答卷列表">
          <AppButton v-for="row in unclaimed" :key="row.paper_id" :disabled="busy" :variant="row.paper_id === paper?.paper_id ? 'primary' : 'ghost'" @click="selectPaper(row.paper_id)">答卷 #{{ row.paper_id }}</AppButton>
        </nav>
        <section v-if="paper" aria-label="保留的批改结果">
          <p>答卷 #{{ paper.paper_id }} · {{ paper.score }} / {{ paper.max_score }} 分</p>
          <p>已解除与 {{ paper.released_from }} 的关联，当前不计入任何学生的成绩或学情。</p>
          <div class="paper-assignment-claim">
            <StudentMatchSelect v-model="claimStudentId" :students="candidates" :disabled="busy" aria-label="确认真实学生" placeholder="核对原卷后选择真实学生" />
            <AppButton variant="primary" :disabled="!claimStudentId || busy" :loading="busy" @click="save('claim')">认领并沿用批改结果</AppButton>
          </div>
          <p>认领会保留原批改与教师确认分，不重新调用模型。已有答卷或成绩的学生不能被覆盖。</p>
          <div class="paper-assignment-sides">
            <AppButton v-if="paper.front_available" :variant="side === 'front' ? 'primary' : 'ghost'" size="small" @click="side = 'front'">正面</AppButton>
            <AppButton v-if="paper.back_available" :variant="side === 'back' ? 'primary' : 'ghost'" size="small" @click="side = 'back'">反面</AppButton>
            <a v-if="paper.front_available || paper.back_available" :href="pageUrl" target="_blank" rel="noopener">查看完整原卷</a>
          </div>
          <img v-if="paper.front_available || paper.back_available" :src="pageUrl" :alt="`待认领答卷${side === 'front' ? '正面' : '反面'}`" />
          <table><thead><tr><th>评分项</th><th>得分</th><th>评分依据</th></tr></thead><tbody><tr v-for="item in paper.items" :key="item.question_id"><td>{{ item.question_id }}</td><td>{{ item.score }}<span v-if="item.teacher_final"> · 教师确认</span></td><td>{{ item.reason || '未记录扣分说明' }}</td></tr></tbody></table>
        </section>
      </div>
    </template>
    <FeedbackBanner v-if="error" tone="error" role="alert">{{ error }}</FeedbackBanner>
    <template #footer>
      <AppButton :disabled="busy" @click="open = false">{{ mode === 'unlink' ? '取消' : '关闭' }}</AppButton>
      <AppButton v-if="mode === 'unlink'" variant="danger" :disabled="loading || !source?.result_id || Boolean(error) || busy" :loading="busy" @click="save('unlink')">解除关联并保留答卷</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.paper-assignment-tools { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); }
.paper-assignment-workspace { display: grid; grid-template-columns: 9rem minmax(0, 1fr); gap: var(--space-5); }
.paper-assignment-workspace nav { display: flex; flex-direction: column; gap: var(--space-2); }
.paper-assignment-workspace section { min-width: 0; }
.paper-assignment-workspace p { margin-block: var(--space-3); }
.paper-assignment-claim { display: flex; align-items: center; gap: var(--space-3); }
.paper-assignment-claim > :first-child { flex: 1; min-width: 0; }
.paper-assignment-sides { display: flex; align-items: center; gap: var(--space-3); margin-block: var(--space-3); }
.paper-assignment-workspace img { display: block; max-width: 100%; max-height: 32rem; object-fit: contain; margin-inline: auto; }
.paper-assignment-workspace table { width: 100%; border-collapse: collapse; margin-top: var(--space-4); }
.paper-assignment-workspace th, .paper-assignment-workspace td { padding: var(--space-2); border-bottom: 1px solid var(--color-border-default); text-align: left; vertical-align: top; }
</style>
