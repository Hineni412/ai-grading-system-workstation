<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Option as TOption } from 'tdesign-vue-next'
import { paperAssignmentsApi, type PaperAssignments, type UnclaimedPaper } from '../../api/paper-assignment'
import { fetchScanStudentOptions, type ScanStudentMatchOption } from '../../api/scan-grading'
import type { ResultsCenterStudent } from '../../api/results-center'
import { useConfirm } from '../../composables/useConfirm'
import { vSelectInput } from '../../lib/utils'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'

const props = withDefaults(defineProps<{ sessionId: number; triggerTarget?: string; showTrigger?: boolean; revision?: number }>(), {
  showTrigger: true,
})
const emit = defineEmits<{
  changed: []
  'disposition-changed': [paperId: number, discarded: boolean]
  refresh: []
}>()
const { confirm } = useConfirm()
const assignments = ref<PaperAssignments | null>(null)
const student = ref<ResultsCenterStudent | null>(null)
const students = ref<ScanStudentMatchOption[]>([])
const paper = ref<UnclaimedPaper | null>(null)
const selectedPaperId = ref<number>()
const claimStudentId = ref<number>()
const choosingStudent = ref(false)
const loadingStudents = ref(false)
const previewFailed = ref(false)
const unlinkCancel = ref<InstanceType<typeof AppButton> | null>(null)
const open = ref(false)
const mode = ref<'unlink' | 'pending'>('pending')
const queue = ref<'pending' | 'discarded'>('pending')
const busy = ref(false)
const loading = ref(false)
const selectingInitialPaper = ref(false)
const error = ref('')
const notice = ref('')
const side = ref<'front' | 'back'>('front')
const trigger = ref<InstanceType<typeof AppButton>>()
let detailRequest = 0
let assignmentsRequest = 0
let mounted = true
const retained = computed(() => assignments.value?.papers.filter(row => row.student_id === null) ?? [])
const unclaimed = computed(() => retained.value.filter(row => !row.discarded))
const discarded = computed(() => retained.value.filter(row => row.discarded))
const visiblePapers = computed(() => queue.value === 'pending' ? unclaimed.value : discarded.value)
const source = computed(() => assignments.value?.papers.find(row => row.student_id === student.value?.student_id))
const candidates = computed(() => {
  const occupied = new Set(assignments.value?.papers.map(row => row.student_id))
  return students.value.filter(candidate => !occupied.has(candidate.id))
})
const pageUrl = computed(() => paper.value ? `/api/sessions/${props.sessionId}/papers/${paper.value.paper_id}/unclaimed/pages/${side.value}` : '')
const hasPage = computed(() => paper.value?.front_available || paper.value?.back_available)
watch(pageUrl, () => { previewFailed.value = false })

function focusCancel(event: Event) {
  if (mode.value !== 'unlink') return
  event.preventDefault()
  void nextTick(() => unlinkCancel.value?.focus())
}

function current(sessionId: number): boolean {
  return mounted && sessionId === props.sessionId
}

async function reload(sessionId: number): Promise<void> {
  const request = ++assignmentsRequest
  const data = await paperAssignmentsApi.list(sessionId)
  if (current(sessionId) && request === assignmentsRequest) assignments.value = data
}
function reloadTrigger(sessionId: number): void {
  if (!props.showTrigger) return
  void reload(sessionId).catch(() => {
    if (current(sessionId)) error.value = '答卷归属暂时无法读取，请重试。'
  })
}
watch(() => props.sessionId, (sessionId) => {
  open.value = false
  loading.value = false
  selectingInitialPaper.value = false
  busy.value = false
  assignments.value = null
  paper.value = null
  notice.value = ''
  error.value = ''
  detailRequest++
  reloadTrigger(sessionId)
}, { immediate: true })
watch(() => props.revision, () => reloadTrigger(props.sessionId))
onBeforeUnmount(() => { mounted = false })

function closeDialog(): void {
  open.value = false
  paper.value = null
  choosingStudent.value = false
  students.value = []
  detailRequest++
  loading.value = false
  selectingInitialPaper.value = false
  error.value = ''
  if (mode.value === 'pending' && props.showTrigger) void nextTick(() => trigger.value?.focus())
}

async function openUnlink(value: ResultsCenterStudent): Promise<void> {
  const sessionId = props.sessionId
  mode.value = 'unlink'
  student.value = value
  error.value = ''
  notice.value = ''
  open.value = true
  loading.value = true
  try {
    await reload(sessionId)
    if (current(sessionId) && !source.value?.result_id) error.value = '该学生没有可解除关联的已批改答卷，请刷新成绩。'
  } catch {
    if (current(sessionId) && open.value) error.value = '答卷归属暂时无法读取，请重新读取。'
  } finally {
    if (current(sessionId)) loading.value = false
  }
}

async function selectPaper(paperId: number | undefined): Promise<void> {
  const request = ++detailRequest
  selectedPaperId.value = paperId
  paper.value = null
  choosingStudent.value = false
  claimStudentId.value = undefined
  error.value = ''
  loading.value = paperId !== undefined
  if (paperId === undefined) return
  try {
    const data = await paperAssignmentsApi.detail(props.sessionId, paperId)
    if (!mounted || request !== detailRequest) return
    paper.value = data
    side.value = data.front_available ? 'front' : 'back'
  } catch (cause) {
    if (mounted && request === detailRequest) error.value = cause instanceof Error ? cause.message : '保留的批改资料无法读取。'
  } finally {
    if (mounted && request === detailRequest) loading.value = false
  }
}

function switchQueue(next: 'pending' | 'discarded'): void {
  if (queue.value === next) return
  queue.value = next
  notice.value = ''
  void selectPaper(visiblePapers.value[0]?.paper_id)
}

async function chooseStudent(): Promise<void> {
  if (busy.value || loadingStudents.value || !paper.value || paper.value.discarded) return
  const request = detailRequest
  const sessionId = props.sessionId
  choosingStudent.value = true
  if (students.value.length) return
  error.value = ''
  loadingStudents.value = true
  try {
    const data = await fetchScanStudentOptions(sessionId)
    if (current(sessionId) && request === detailRequest) students.value = data
  } catch {
    if (current(sessionId) && request === detailRequest) {
      choosingStudent.value = false
      error.value = '学生名单暂时无法读取，请重新打开认领。'
    }
  } finally {
    loadingStudents.value = false
  }
}

async function openPending(preferredPaperId?: number): Promise<void> {
  if (busy.value) return
  const sessionId = props.sessionId
  const request = ++detailRequest
  mode.value = 'pending'
  paper.value = null
  selectingInitialPaper.value = true
  error.value = ''
  notice.value = ''
  open.value = true
  try {
    await reload(sessionId)
  } catch {
    if (current(sessionId) && request === detailRequest) {
      selectingInitialPaper.value = false
      error.value = '答卷列表暂时无法读取，请重试。'
    }
    return
  }
  if (!current(sessionId) || request !== detailRequest) return
  selectingInitialPaper.value = false
  const preferred = retained.value.find(row => row.paper_id === preferredPaperId)
  queue.value = (preferred?.discarded || !unclaimed.value.length) && discarded.value.length ? 'discarded' : 'pending'
  await selectPaper(preferred?.paper_id ?? visiblePapers.value[0]?.paper_id)
  if (preferredPaperId !== undefined && current(sessionId) && selectedPaperId.value === preferredPaperId) await chooseStudent()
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
    await paperAssignmentsApi.change(sessionId, paperId, revision, { action, studentId })
    if (!current(sessionId)) return
    closeDialog()
    notice.value = action === 'unlink' ? '已解除关联。原学生本场记为缺考，原卷与批改结果已保留待认领。' : '已认领答卷并沿用原批改结果。'
    emit('changed')
    if (props.showTrigger) await reload(sessionId)
    if (current(sessionId) && props.showTrigger) void nextTick(() => trigger.value?.focus())
  } catch (cause) {
    if (current(sessionId)) error.value = cause instanceof Error ? cause.message : '保存未完成，请刷新核对。'
  } finally {
    if (current(sessionId)) busy.value = false
  }
}

async function setDisposition(paperId: number, revision: number, discard: boolean): Promise<void> {
  if (busy.value || loading.value) return
  const sessionId = props.sessionId
  busy.value = true
  try {
    if (discard && !await confirm({
      title: `弃用答卷 #${paperId}？`,
      message: '这份答卷会移出待认领列表。原卷、逐题批改和教师确认分会保留，日后可恢复为待认领。',
      confirmLabel: '确认弃用',
      danger: true,
    })) return
    if (!current(sessionId)) return
    error.value = ''
    notice.value = ''
    await paperAssignmentsApi.change(sessionId, paperId, revision, { action: discard ? 'discard' : 'restore' })
    if (!current(sessionId)) return
    notice.value = discard ? `答卷 #${paperId} 已弃用。` : `答卷 #${paperId} 已恢复为待认领。`
    emit('disposition-changed', paperId, discard)
    if (open.value) {
      const updated = retained.value.find(row => row.paper_id === paperId)
      if (updated) updated.discarded = discard
      if (!discard) queue.value = 'pending'
      await selectPaper(discard ? visiblePapers.value[0]?.paper_id : paperId)
    }
  } catch (cause) {
    if (current(sessionId)) error.value = cause instanceof Error ? cause.message : '操作未能确认，请刷新核对。'
  } finally {
    if (current(sessionId)) busy.value = false
  }
}

async function refreshAssignments(): Promise<void> {
  error.value = ''
  if (!props.showTrigger) {
    emit('refresh')
    return
  }
  const sessionId = props.sessionId
  try {
    await reload(sessionId)
  } catch {
    if (current(sessionId)) error.value = '答卷归属暂时无法读取，请重试。'
  }
}

defineExpose({ openUnlink, openPending, setDisposition, busy })
</script>

<template>
  <Teleport v-if="showTrigger && retained.length" :to="triggerTarget || 'body'" :disabled="!triggerTarget" defer>
    <AppButton
      ref="trigger"
      class="paper-assignment-trigger"
      variant="secondary"
      size="small"
      aria-haspopup="dialog"
      :disabled="busy"
      @click="openPending()"
    >
      {{ unclaimed.length ? `待认领答卷 · ${unclaimed.length} 份` : `已弃用答卷 · ${discarded.length} 份` }}
    </AppButton>
  </Teleport>
  <div v-if="!open && (notice || error)" class="paper-assignment-feedback">
    <span v-if="notice" role="status">{{ notice }}</span>
    <FeedbackBanner v-if="error" tone="error" role="alert" :description="error" action-label="刷新答卷状态" @action="refreshAssignments" />
  </div>
  <AppDialog
    :open="open"
    :title="mode === 'unlink' ? '解除错误的学生关联' : '答卷归属'"
    :width="mode === 'pending' ? 'wide' : 'default'"
    :dismissible="!busy"
    @open-auto-focus="focusCancel"
    @update:open="value => { if (!value) closeDialog() }"
  >
    <template v-if="mode === 'unlink'">
      <StatePanel v-if="loading" kind="loading" title="正在读取答卷资料…" />
      <div v-else-if="student" class="paper-assignment-unlink">
        <p><strong>{{ student.student_name }}</strong> · {{ student.student_code }} · 当前 {{ student.current_score }} / {{ student.max_score }} 分</p>
        <p>确认后，该学生本场记为缺考。这份卷的成绩、排名、错因和学情证据不再归给该学生，已保存的错误个人报告停止使用。</p>
        <p>原卷、逐题批改和教师确认分会完整保留待认领。其他考试记录保持原样。</p>
        <p>系统先自动备份。保存失败时保留原有归属，不调用模型。</p>
      </div>
    </template>
    <template v-else>
      <StatePanel v-if="selectingInitialPaper" kind="loading" title="正在读取答卷列表…" />
      <template v-else>
        <div class="paper-assignment-queues">
          <div class="app-segmented" role="group" aria-label="答卷状态">
            <button type="button" :disabled="busy" :aria-pressed="queue === 'pending'" @click="switchQueue('pending')">
              待认领 {{ unclaimed.length }}
            </button>
            <button type="button" :disabled="busy" :aria-pressed="queue === 'discarded'" @click="switchQueue('discarded')">
              已弃用 {{ discarded.length }}
            </button>
          </div>
          <AppSelect
            v-select-input
            v-if="visiblePapers.length > 1"
            :value="selectedPaperId"
            aria-label="选择答卷"
            :disabled="busy"
            @change="value => { if (typeof value === 'number') selectPaper(value) }"
          >
            <TOption v-for="row in visiblePapers" :key="row.paper_id" :value="row.paper_id" :label="`答卷 #${row.paper_id}`" />
          </AppSelect>
        </div>
        <p v-if="notice" class="paper-assignment-notice" role="status">{{ notice }}</p>
        <StatePanel v-if="loading" kind="loading" title="正在读取答卷资料…" />
        <section v-else-if="paper" aria-label="保留的批改结果" class="paper-assignment-workspace">
          <div class="paper-assignment-heading">
            <div>
              <div class="paper-assignment-title">
                <h3>答卷 #{{ paper.paper_id }}</h3>
                <StatusBadge :tone="paper.discarded ? 'neutral' : 'warning'" :label="paper.discarded ? '已弃用' : '待认领'" />
              </div>
              <p>{{ paper.discarded ? '原卷、逐题批改和教师确认分已保留。' : '已解除错误关联，当前未计入学生成绩或学情。' }}</p>
            </div>
            <div v-if="paper.discarded || !choosingStudent" class="paper-assignment-actions">
              <AppButton v-if="paper.discarded" size="small" :disabled="busy" @click="setDisposition(paper.paper_id, paper.revision, false)">恢复为待认领</AppButton>
              <template v-else>
                <AppButton size="small" :disabled="busy" @click="chooseStudent">认领答卷</AppButton>
                <AppButton variant="ghost" class="is-danger" size="small" :disabled="busy" @click="setDisposition(paper.paper_id, paper.revision, true)">弃用答卷</AppButton>
              </template>
            </div>
          </div>
          <div v-if="choosingStudent && !paper.discarded" class="paper-assignment-form">
            <StatePanel v-if="loadingStudents" compact kind="loading" title="正在读取可认领的学生" />
            <StatePanel v-else-if="!candidates.length" compact kind="empty" title="当前没有可认领的学生"
              description="已有答卷的学生不能重复认领。">
              <template #actions><AppButton size="small" @click="choosingStudent = false">返回答卷</AppButton></template>
            </StatePanel>
            <div v-else class="paper-assignment-claim">
              <StudentMatchSelect
                v-model="claimStudentId" :students="candidates" :disabled="busy"
                aria-label="选择认领学生" placeholder="姓名、学号或拼音"
              />
              <AppButton variant="primary" :disabled="!claimStudentId || busy" :loading="busy" @click="save('claim')">确认认领</AppButton>
              <AppButton variant="ghost" :disabled="busy" @click="choosingStudent = false">取消</AppButton>
            </div>
            <p>沿用原批改和教师确认分，无需重新调用模型。</p>
          </div>
          <div v-if="hasPage" class="paper-assignment-preview">
            <div class="paper-assignment-preview-bar">
              <strong>原卷预览</strong>
              <div class="paper-assignment-actions">
                <div class="app-segmented" role="group" aria-label="答卷正反面">
                  <button v-if="paper.front_available" type="button" :aria-pressed="side === 'front'" @click="side = 'front'">正面</button>
                  <button v-if="paper.back_available" type="button" :aria-pressed="side === 'back'" @click="side = 'back'">反面</button>
                </div>
                <AppButton as="a" :href="pageUrl" target="_blank" rel="noopener" variant="preview" size="small">查看完整原卷</AppButton>
              </div>
            </div>
            <StatePanel v-if="previewFailed" compact kind="error" title="原卷预览暂时无法读取"
              retry-label="重新读取" @retry="previewFailed = false" />
            <img v-else :key="pageUrl" :src="pageUrl" :alt="`答卷 #${paper.paper_id} ${side === 'front' ? '正面' : '反面'}`" @error="previewFailed = true" />
          </div>
          <details class="paper-assignment-record">
            <summary>原批改结果 · {{ paper.score }} / {{ paper.max_score }} 分</summary>
            <table>
              <thead><tr><th>评分项</th><th>得分</th><th>评分依据</th></tr></thead>
              <tbody><tr v-for="item in paper.items" :key="item.question_id">
                <td>{{ item.question_id }}</td>
                <td>{{ item.score }}<span v-if="item.teacher_final"> · 教师确认</span></td>
                <td>{{ item.reason || '未记录扣分说明' }}</td>
              </tr></tbody>
            </table>
            <p>原关联学生：{{ paper.released_from }} · {{ paper.released_at }}</p>
          </details>
        </section>
        <StatePanel v-else-if="!error" compact kind="empty" :title="queue === 'pending' ? '没有待认领答卷' : '没有已弃用答卷'">
          <template v-if="queue === 'pending' && discarded.length" #actions>
            <AppButton size="small" :disabled="busy" @click="switchQueue('discarded')">查看已弃用答卷</AppButton>
          </template>
        </StatePanel>
      </template>
    </template>
    <FeedbackBanner v-if="error" tone="error" role="alert" :description="error"
      :action-label="busy ? undefined : '重新读取答卷'" @action="mode === 'unlink' && student ? openUnlink(student) : openPending()" />
    <template v-if="mode === 'unlink'" #footer>
      <AppButton ref="unlinkCancel" :disabled="busy" @click="closeDialog">取消</AppButton>
      <AppButton variant="danger" :disabled="loading || !source?.result_id || Boolean(error) || busy" :loading="busy" @click="save('unlink')">解除关联并保留答卷</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.paper-assignment-trigger :deep(.app-button__label) { white-space: nowrap; }
.paper-assignment-feedback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-3);
  font-size: var(--font-size-dense);
}
.paper-assignment-feedback > span, .paper-assignment-notice { color: var(--color-success); }
.paper-assignment-queues, .paper-assignment-title, .paper-assignment-actions, .paper-assignment-claim {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.paper-assignment-queues { margin-bottom: var(--space-3); }
.paper-assignment-queues .app-select { width: 10rem; }
.paper-assignment-heading, .paper-assignment-preview-bar {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: var(--space-2) var(--space-3);
  flex-wrap: wrap;
}
.paper-assignment-title h3 { margin: 0; font-size: var(--font-size-h3); }
.paper-assignment-heading p, .paper-assignment-form p, .paper-assignment-record p {
  margin: var(--space-1) 0 0;
  font-size: var(--font-size-dense);
  color: var(--color-text-secondary);
}
.paper-assignment-form { margin-top: var(--space-3); }
.paper-assignment-claim > :first-child { flex: 1 1 15rem; min-width: 0; }
.paper-assignment-preview {
  margin-top: var(--space-3);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-panel);
  overflow: hidden;
  background: var(--color-bg-subtle);
}
.paper-assignment-preview-bar {
  align-items: center;
  background: var(--color-bg-surface);
  padding: var(--space-1) var(--space-3);
  border-bottom: 1px solid var(--color-border-default);
  font-size: var(--font-size-dense);
}
.paper-assignment-preview img {
  display: block;
  max-width: 100%;
  max-height: 23rem;
  margin-inline: auto;
  object-fit: contain;
}
.paper-assignment-record { margin-top: var(--space-3); }
.paper-assignment-record summary { font-weight: var(--font-weight-medium); cursor: pointer; }
.paper-assignment-record table { width: 100%; border-collapse: collapse; margin: var(--space-2) 0; }
.paper-assignment-record th, .paper-assignment-record td {
  padding: var(--space-2);
  border-bottom: 1px solid var(--color-border-default);
  text-align: left;
  vertical-align: top;
}
</style>
