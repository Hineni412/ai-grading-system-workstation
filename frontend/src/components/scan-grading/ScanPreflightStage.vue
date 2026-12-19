<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowRight, ArrowUp, ChevronLeft, ChevronRight, CircleCheck, FileText, FolderOpen, Info, Maximize2, Minus, Plus, Search, Upload } from '@lucide/vue'
import { Checkbox as TCheckbox, Option as TOption } from 'tdesign-vue-next'
import { vSelectInput } from '../../lib/utils'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { Input } from '../ui/input'
import { formatClassName } from '../../utils/class-label'
import PaperAssignmentTools from '../results-center/PaperAssignmentTools.vue'
import ScanPaperImage from './ScanPaperImage.vue'
import ScanPaperHeader from './ScanPaperHeader.vue'
import { useScanHeaderFrame } from './useScanHeaderFrame'
import ScanConflictComparison from './ScanConflictComparison.vue'
import StudentMatchSelect from './StudentMatchSelect.vue'
import type { ScanStageId } from './scan-stage'
import {
  PREFLIGHT_TRACK,
  REVIEW_FILTERS,
  formatBytes,
  type ReviewFilter,
  type ScanPreflightController,
} from './useScanPreflight'

const props = defineProps<{ recon: ScanPreflightController }>()
const emit = defineEmits<{ 'select-stage': [id: ScanStageId] }>()

const {
  store,
  selectedStudents,
  lastPick,
  pickStudent,
  undoPick,
  scrollPosition,
  decisionNotice,
  decisionFailed,
  savingDecisionCount,
  editableUploadBatch,
  uploadFrozen,
  inputChanged,
  preflightActive,
  preflightProgress,
  preflightProgressText,
  preflightTrackIndex,
  pendingCount,
  preflightPageAssignment,
  reviewFilter,
  reviewSearch,
  selectedRow,
  selectedRowIndex,
  filteredReviewRows,
  reviewListItems,
  reviewRows,
  reviewCounts,
  nextNonEmptyFilter,
  selectedConflict,
  assignedLabels,
  selectedRowId,
  selectedMatches,
  detailSide,
  detailImageUrl,
  selectRow,
  stepRow,
  jumpToRow,
  setReviewFilter,
  onReviewListKeydown,
  rowDisplayName,
  rowStudent,
  rowStatusLabel,
  pendingPickName,
  rowSuggestions,
  applySuggestion,
  suggestionLabel,
  matchMethodLabel,
  itemText,
  itemSourceLabel,
  decisionFor,
  decisionStatus,
  submitDecisions,
  saveDecision,
  conflictMessages,
  transferMatch,
  keepConflictTarget,
  openViewer,
  chooseFiles,
  chooseAppendFiles,
  confirmReplacement,
  otherAssignedPapers,
} = props.recon

const batchOpen = ref(false)
const mountedSession = store.sessionId
const reviewList = ref<HTMLElement>()
const reviewDetail = ref<HTMLElement>()
const canvas = ref<HTMLElement>()
const zoom = ref(100)
const headerFrame = useScanHeaderFrame(() => reviewRows.value.length ? store.sessionId : null)
const hasQuery = computed(() => Boolean(reviewSearch.value.trim()))
const detectedName = computed(() => {
  const row = selectedRow.value
  if (!row) return ''
  const name = itemText(row.item, 'detected_name')
  return name.replace(/\s/g, '') === rowDisplayName(row).replace(/\s/g, '') ? '' : name
})
const checked = computed(() => store.preflight && store.matchReady && !pendingCount.value
  && !store.preflight.summary.conflicting_papers && !store.replacementBatch && !preflightActive.value && !inputChanged.value)

const sourcePage = computed(() => {
  if (!selectedRow.value) return ''
  const label = itemSourceLabel(selectedRow.value.item)
  // 来源页按正、反面排序，扫描文件里可能是倒序页码。
  return label.replace(/第\s*(\d+)\s*-\s*(\d+)\s*页$/, detailSide.value === 'front' ? '第 $1 页' : '第 $2 页')
})
function focusSelection(event: KeyboardEvent) {
  if (!event.isComposing) reviewList.value?.querySelector<HTMLElement>('[aria-current="true"]')?.focus()
}
async function setZoom(next: number) {
  const area = canvas.value
  if (!area) return
  const factor = next / zoom.value
  const left = (area.scrollLeft + area.clientWidth / 2) * factor - area.clientWidth / 2
  const top = area.scrollTop * factor
  zoom.value = next
  await nextTick()
  area.scrollTo({ left, top })
}
const hasEditableRows = computed(() => reviewRows.value.some(row =>
  row.item.back_media_url && !row.item.assignment_locked && row.item.assignment_paper_id == null))

function revealSelection(): void {
  const list = reviewList.value
  const selected = list?.querySelector<HTMLElement>('[aria-current="true"]')
  if (!list || !selected) return
  const padding = list.querySelector<HTMLElement>('.scan-review-subheader')?.offsetHeight ?? 0
  const row = selected.getBoundingClientRect()
  const bounds = list.getBoundingClientRect()
  if (row.top < bounds.top + padding) list.scrollTop += row.top - bounds.top - padding
  else if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom
}
watch([reviewFilter, () => selectedRow.value?.key, reviewSearch], ([, key], [, previous]) => {
  revealSelection()
  if (key !== previous && reviewDetail.value) reviewDetail.value.scrollTop = 0
}, { flush: 'post' })
watch(detailImageUrl, () => canvas.value?.scrollTo(0, 0), { flush: 'post' })
watch(() => store.sessionId, () => { zoom.value = 100 })
onMounted(() => {
  if (reviewList.value) reviewList.value.scrollTop = scrollPosition.list
  if (canvas.value) canvas.value.scrollTop = scrollPosition.detail
  revealSelection()
})
onBeforeUnmount(() => {
  if (mountedSession !== store.sessionId) return
  scrollPosition.list = reviewList.value?.scrollTop ?? 0
  scrollPosition.detail = canvas.value?.scrollTop ?? 0
})
const batchTab = ref<'overview' | 'files'>('overview')
const appendInput = ref<HTMLInputElement>()
const batchTrigger = ref<InstanceType<typeof AppButton>>()
const assignmentTools = ref<InstanceType<typeof PaperAssignmentTools>>()
const showBatch = computed(() => !store.replacementBatch && (uploadFrozen.value || Boolean(store.preflight)))
const visibleFilters = computed(() => REVIEW_FILTERS.filter(({ key }) => (
  (key !== 'discarded' && key !== 'auto') || reviewCounts.value[key] > 0 || reviewFilter.value === key
)))
const selectedPaperId = computed(() => {
  const id = selectedRow.value?.item.assignment_paper_id
  return typeof id === 'number' ? id : null
})
const assignmentDisabled = computed(() => (
  !store.canEditDecisions || Boolean(store.busyAction) || Boolean(assignmentTools.value?.busy)
))

watch(() => store.sessionId, () => { batchOpen.value = false })

function setBatchOpen(open: boolean): void {
  batchOpen.value = open
  if (!open) void nextTick(() => batchTrigger.value?.focus())
}

function appendFiles(event: Event): void {
  if ((event.target as HTMLInputElement).files?.length) setBatchOpen(false)
  chooseAppendFiles(event)
}

function changeDisposition(discard: boolean): void {
  const id = selectedPaperId.value
  const revision = store.preflight?.assignment_revision
  if (assignmentDisabled.value || id === null || revision == null) return
  void assignmentTools.value?.setDisposition(id, revision, discard)
}

async function refreshDisposition(paperId: number, discarded: boolean): Promise<void> {
  const sessionId = store.sessionId
  await store.refreshPreflight()
  if (sessionId !== store.sessionId || discarded) return
  const row = reviewRows.value.find(item => item.item.assignment_paper_id === paperId && !item.item.discarded)
  if (row) {
    setReviewFilter('todo')
    selectRow(row)
  }
}

function selectStage(id: ScanStageId): void {
  emit('select-stage', id)
}
</script>

<template>
  <section class="scan-stage scan-preflight" aria-labelledby="prepare-title">
    <div class="scan-stage__heading">
      <div class="scan-preflight__summary">
        <h2 id="prepare-title">
          <CircleCheck v-if="checked" :size="28" aria-hidden="true" />
          <template v-if="store.preflight && !store.replacementBatch && !preflightActive && !inputChanged">
            {{ store.preflight.summary.conflicting_papers ? '先核对答卷归属冲突'
              : pendingCount ? '还有 ' + pendingCount + ' 份答卷待核对'
                : store.matchReady ? '答卷已核对' : '答卷与预检' }}
          </template>
          <template v-else>答卷与预检</template>
        </h2>
        <div v-if="store.preflight && !store.replacementBatch" class="scan-stats" data-scan-reconciliation>
          <span>扫描 <strong>{{ store.preflight.summary.total_pages }}</strong> 页</span>
          <span>有效可批改 <strong>{{ store.preflight.summary.ready_to_grade ?? 0 }}</strong> 份</span>
          <span v-if="store.preflight.summary.conflicting_papers" class="scan-stats__warn">
            归属冲突 <strong>{{ store.preflight.summary.conflicting_papers }}</strong> 份
          </span>
          <span v-if="pendingCount" class="scan-stats__warn">{{ store.matchReady ? '可稍后处理' : '待核对' }} <strong>{{ pendingCount }}</strong> 份</span>
          <span v-if="selectedMatches.length">已选未保存 <strong>{{ selectedMatches.length }}</strong> 份</span>
        </div>
        <span v-if="checked && store.uploadBlocker && !store.replacementRecovery" class="scan-preflight__notice" role="status">
          <Info :size="15" aria-hidden="true" />{{ store.uploadBlocker }}
        </span>
      </div>
      <div class="scan-stage__side">
        <AppButton v-if="showBatch" ref="batchTrigger" size="small" aria-haspopup="dialog"
          @click="batchTab = store.preflight ? 'overview' : 'files'; setBatchOpen(true)">
          <FolderOpen aria-hidden="true" :size="15" /> 批次详情
        </AppButton>
        <strong v-else-if="editableUploadBatch?.file_count">{{ editableUploadBatch.file_count }} 个文件 · {{ formatBytes(editableUploadBatch.total_bytes) }}</strong>
        <AppButton v-if="store.matchReady" size="small" :disabled="assignmentDisabled"
          variant="primary" @click="selectStage('grade')">进入批改 <ArrowRight aria-hidden="true" :size="15" /></AppButton>
      </div>
    </div>
    <p v-if="store.replacementBatch" class="scan-warning app-notice">
      <strong>正在准备替换答卷。</strong>旧答卷和已有成果目前仍然保留；只有点击“确认替换并开始预检”后才会永久清除。
    </p>
    <FeedbackBanner
      v-if="store.replacementRecovery"
      tone="warning"
      :title="store.replacementRecovery === 'cleanup_pending' ? '新答卷已生效' : '旧版替换待核对'"
      :description="store.replacementRecovery === 'cleanup_pending' ? '旧资料仍待清理。清理完成后即可运行预检。' : store.uploadBlocker"
      :action-label="store.busyAction ? undefined : '刷新工作区'"
      @action="store.refreshPreflight"
    />
    <p v-else-if="store.uploadBlocker && !preflightActive && !checked" class="scan-warning app-notice" role="status">{{ store.uploadBlocker }}</p>
    <label v-if="!uploadFrozen" class="scan-drop" :data-disabled="!store.canUploadAction(store.draftUploadAction)">
      <input class="sr-only" type="file" multiple accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
        :disabled="!store.canUploadAction(store.draftUploadAction)" @change="chooseFiles">
      <span class="scan-drop__icon" aria-hidden="true"><Upload /></span>
      <strong>{{ editableUploadBatch?.file_count ? '继续添加答卷' : '选择答卷文件' }}</strong>
      <span>可多选 PDF、JPG 或 PNG，重复内容会自动跳过。</span>
      <small v-if="!editableUploadBatch?.file_count">添加后开始预检，核对学生归属和异常页。</small>
    </label>
    <p v-if="store.busyAction === 'upload'" class="scan-start-summary" role="status">正在上传答卷并检查重复文件…</p>
    <div v-if="!uploadFrozen && editableUploadBatch?.files.length" class="scan-file-list">
      <div v-for="file in editableUploadBatch.files" :key="file.id">
        <span><strong>{{ file.name }}</strong><small>{{ file.sha256_prefix }} · {{ formatBytes(file.size_bytes) }}</small></span>
        <AppButton class="is-danger" v-if="editableUploadBatch.state === 'draft'" variant="ghost" :aria-label="`移除 ${file.name}`"
          :disabled="!store.canUploadAction(store.draftUploadAction)" @click="store.remove(file.id)">移除</AppButton>
      </div>
    </div>
    <div v-if="store.canChooseEnhancement" class="scan-image-choice">
        <div class="scan-enhancement-option">
          <TCheckbox v-model="store.enhanceImages" :disabled="!store.canUploadAction(store.draftUploadAction) && !store.canUploadAction('preflight')" aria-describedby="scan-enhancement-help">
            图像增强（可选）
          </TCheckbox>
        </div>
        <p id="scan-enhancement-help">底纹较重时可尝试灰度增强。清晰扫描件建议关闭，以免浅线变淡。</p>
        <small>本批姓名识别、AI 批改、继续、重试和补批会沿用本次选择。原卷保留。</small>
    </div>
    <div v-if="store.replacementBatch" class="scan-stage__actions">
      <AppButton variant="secondary" :disabled="!store.replacementBatch.file_count || !store.canUploadAction('upload_replacement')" @click="store.clear">清空新答卷</AppButton>
      <AppButton variant="secondary" :disabled="!store.canUploadAction('cancel_replacement')" @click="store.cancelReplacement">取消重新上传</AppButton>
      <AppButton variant="primary" :disabled="!store.canUploadAction('commit_replacement')" @click="confirmReplacement">确认替换并开始预检</AppButton>
    </div>
    <div v-else-if="store.uploadBatch?.state === 'draft'" class="scan-stage__actions">
      <AppButton variant="secondary" :disabled="!store.uploadBatch.file_count || !store.canUploadAction('upload_draft')" @click="store.clear">清空</AppButton>
      <AppButton variant="primary" :loading="store.busyAction === 'preflight'" loading-label="正在启动预检"
        :disabled="!store.canUploadAction('preflight')" @click="store.analyze">开始预检</AppButton>
    </div>

    <div v-if="preflightActive" class="scan-progress" role="status" aria-live="polite">
      <div class="scan-progress__copy">
        <div>
          <strong>扫描预检 {{ preflightProgress }}%</strong>
          <span>{{ preflightProgressText }}</span>
        </div>
        <span>{{ store.preflightJob?.stage || '准备中' }}</span>
      </div>
      <ol class="scan-preflight-track" aria-label="预检步骤">
        <li
          v-for="(label, index) in PREFLIGHT_TRACK" :key="label"
          :class="{ 'is-current': index === preflightTrackIndex, 'is-done': index < preflightTrackIndex }"
        >{{ label }}</li>
      </ol>
      <progress :value="preflightProgress" max="100" aria-label="扫描预检进度">
        {{ preflightProgress }}%
      </progress>
      <p v-if="store.preflight">正在生成新结果，下方暂时显示上一次完整预检结果。</p>
    </div>
    <StatePanel v-if="!store.preflight && uploadFrozen && !preflightActive && !store.replacementRecovery"
      :kind="store.preflightJobId || store.busyAction === 'preflight' ? 'loading' : 'empty'"
      :title="store.preflightJobId || store.busyAction === 'preflight' ? '正在读取预检进度' : '这批答卷还没有预检结果'">
      <template #actions><AppButton v-if="store.uploadBatch?.state === 'frozen' && !store.preflightJobId" data-action="retry-preflight" variant="secondary"
        :disabled="!store.canUploadAction('preflight')" @click="store.analyze">运行或重新运行预检</AppButton></template>
    </StatePanel>
    <template v-else-if="store.preflight && !store.replacementBatch">
      <FeedbackBanner
        v-if="inputChanged"
        tone="warning"
        :title="store.preflight.appended_file_count ? `${store.preflight.appended_file_count} 个新增文件待预检` : '答卷文件已变化，待重新预检'"
        description="重新预检会保留原有匹配决定。"
      >
        <AppButton variant="secondary" size="small" class="justify-self-start" :disabled="!store.canUploadAction('preflight')" @click="store.analyze">重新运行预检</AppButton>
      </FeedbackBanner>
      <FeedbackBanner v-if="store.preflight.grading_blockers.length && !inputChanged && !store.preflight.summary.conflicting_papers"
        tone="warning" :description="store.preflight.grading_blockers[0]?.message" />
      <PaperAssignmentTools v-if="store.sessionId" ref="assignmentTools" :session-id="store.sessionId" :show-trigger="false"
        @changed="store.refreshPreflight" @refresh="store.refreshPreflight" @disposition-changed="refreshDisposition" />
      <div v-if="reviewRows.length" class="scan-review">
        <nav class="scan-review-nav" aria-label="答卷核对列表">
          <div class="scan-review-filters">
            <strong>答卷列表</strong>
            <AppSelect v-select-input size="small" :value="reviewFilter" aria-label="筛选答卷"
              @change="value => setReviewFilter(value as ReviewFilter)">
              <TOption v-for="filter in visibleFilters" :key="filter.key" :value="filter.key"
                :label="`${filter.label} · ${reviewCounts[filter.key]} ${filter.key === 'auto' || filter.key === 'discarded' ? '份' : '项'}`" />
            </AppSelect>
          </div>
          <div class="scan-review-search">
            <Search :size="15" aria-hidden="true" />
            <Input v-model="reviewSearch" type="search" placeholder="姓名、学号或班级" aria-label="搜索当前列表答卷"
              autocomplete="off" @keydown.enter="focusSelection" @keydown.down="focusSelection" @keydown.esc="reviewSearch = ''" />
          </div>
          <div ref="reviewList" class="scan-review-list" @keydown="onReviewListKeydown">
            <template v-for="(entry, index) in reviewListItems" :key="entry.key">
              <div v-if="entry.type === 'subheader'" class="scan-review-subheader">{{ entry.text }}</div>
              <button
                v-else-if="entry.row" type="button" class="scan-review-item app-choice-mark"
                :data-row-key="entry.row.key"
                :tabindex="selectedRow?.key === entry.row.key ? 0 : -1"
                :title="`${rowDisplayName(entry.row)} · ${itemSourceLabel(entry.row.item)}`"
                :aria-current="selectedRow?.key === entry.row.key ? 'true' : undefined"
                @click="selectRow(entry.row)"
              >
                <span v-if="reviewFilter !== 'todo'" class="scan-review-item__number">{{ String(index + 1).padStart(2, '0') }}</span>
                <span class="scan-review-item__line">
                  <strong>{{ rowDisplayName(entry.row) }}</strong>
                  <span v-if="(reviewFilter === 'done' || reviewFilter === 'auto') && rowStudent(entry.row)" class="scan-review-item__class"
                    :title="formatClassName(rowStudent(entry.row)?.class_name)">
                    {{ formatClassName(rowStudent(entry.row)?.class_name) }}
                  </span>
                  <span v-else class="scan-review-item__tag" :data-kind="entry.row.item.discarded ? 'discarded' : entry.row.bucket">{{ rowStatusLabel(entry.row) }}</span>
                </span>
                <span class="scan-review-item__meta-line">
                  <small class="scan-review-item__meta">
                    {{ itemSourceLabel(entry.row.item) || (entry.row.targetType === 'group' ? '答卷' : '异常答卷') }}<template v-if="entry.row.targetType === 'group' && !entry.row.item.assignment_locked"> · {{ matchMethodLabel(entry.row.item) }}</template>
                  </small>
                  <small v-if="pendingPickName(entry.row)" class="scan-review-item__pick" :title="pendingPickName(entry.row)">已选：{{ pendingPickName(entry.row) }}</small>
                </span>
              </button>
            </template>
          </div>
          <div class="scan-review-footer">
            <div v-if="hasEditableRows" class="scan-match-actions">
              <AppButton variant="secondary" size="small" data-match-selected
                :loading="store.busyAction === 'decisions'" loading-label="正在保存匹配结果"
                :disabled="!selectedMatches.length || !store.canEditDecisions || Boolean(store.busyAction)" @click="submitDecisions(selectedMatches, true)">
                一键匹配<template v-if="selectedMatches.length">（{{ selectedMatches.length }} 项）</template>
              </AppButton>
              <small>跨筛选保存，重复归属需手动处理。</small>
            </div>
            <div class="scan-match-feedback" :tabindex="savingDecisionCount || decisionNotice ? 0 : undefined">
              <p v-if="savingDecisionCount" class="scan-decision-state" role="status">正在保存 {{ savingDecisionCount }} 项，请稍候…</p>
              <p v-else-if="decisionNotice" data-match-result :class="decisionFailed ? 'scan-match-conflict' : 'scan-decision-state'" :role="decisionFailed ? 'alert' : 'status'">{{ decisionNotice }}</p>
              <p v-else-if="selectedMatches.length" role="status">已选 {{ selectedMatches.length }} 份，尚未保存。</p>
              <p v-else class="scan-review-count">
                <span>{{ hasQuery ? '找到' : '共' }} {{ filteredReviewRows.length }} 份</span>
                <kbd><ArrowUp :size="12" /></kbd><kbd><ArrowDown :size="12" /></kbd> 切换答卷
              </p>
            </div>
          </div>
        </nav>
        <section ref="reviewDetail" class="scan-review-detail" aria-label="当前答卷">
          <template v-if="selectedRow">
            <ScanPaperHeader :key="selectedRow.key + ':' + selectedRow.item.front_media_url" :row="selectedRow"
              :student="rowStudent(selectedRow)" :name="rowDisplayName(selectedRow)" :status="rowStatusLabel(selectedRow)"
              :frame="headerFrame" :session-id="store.sessionId">
              <template v-if="selectedPaperId !== null">
                <AppButton v-if="selectedRow.item.discarded" size="small" :disabled="assignmentDisabled" @click="changeDisposition(false)">恢复为待认领</AppButton>
                <template v-else>
                  <AppButton size="small" :disabled="assignmentDisabled" @click="assignmentTools?.openPending(selectedPaperId)">认领答卷</AppButton>
                  <AppButton variant="ghost" class="is-danger" size="small" :disabled="assignmentDisabled" @click="changeDisposition(true)">弃用答卷</AppButton>
                </template>
              </template>
            </ScanPaperHeader>
            <div v-if="selectedPaperId !== null" class="scan-review-detail__summary">
              {{ selectedRow.item.discarded ? '原卷、逐题批改和教师确认分已保留。' : '已解除错误关联，当前未计入学生成绩或学情。' }}
            </div>
            <div v-else class="scan-review-detail__decision">
              <div class="scan-review-detail__messages">
                <small v-if="detectedName">识别姓名：{{ detectedName }}</small>
                <small v-if="selectedRow.item.issue_type === 'ambiguous_name'">名单中有重名，请按学号和班级选择。</small>
                <small v-if="selectedRow.targetType === 'issue' && !selectedRow.item.back_media_url" class="scan-match-conflict">
                  {{ itemText(selectedRow.item, 'message') || '请核对原卷页码，补齐答卷后重新预检。' }}
                </small>
                <small v-if="conflictMessages(selectedRow.targetType, String(selectedRow.item.id))" class="scan-match-conflict">{{ conflictMessages(selectedRow.targetType, String(selectedRow.item.id)) }}</small>
                <small v-else-if="selectedRow.targetType === 'group' && !selectedRow.item.assignment_locked && !decisionFor('group', String(selectedRow.item.id))" class="scan-decision-state">
                  {{ selectedRow.item.student_id == null ? '请按学号和班级确认学生。' : '已自动匹配，如有误可更正。' }}
                </small>
                <small v-if="!selectedRow.item.assignment_locked && decisionFor(selectedRow.targetType, String(selectedRow.item.id))"
                  :data-saved-decision="selectedRow.key" class="scan-decision-state">
                  {{ decisionStatus(decisionFor(selectedRow.targetType, String(selectedRow.item.id))) }}
                </small>
              </div>
              <ScanConflictComparison v-if="selectedConflict && selectedConflict.card.targets.length > 1 && store.sessionId"
                :frame="headerFrame" :conflict="selectedConflict" :disabled="assignmentDisabled"
                @jump="jumpToRow"
                @view="target => target.item && openViewer(target.targetType, target.item, 'front')"
                @keep="target => selectedConflict && keepConflictTarget(selectedConflict.card, target)" />
              <div v-if="!selectedRow.item.assignment_locked && rowSuggestions(selectedRow).length" class="scan-review-detail__suggest">
                <span>候选，需看卷确认</span>
                <button
                  v-for="suggestion in rowSuggestions(selectedRow)" :key="suggestion.student_id"
                  type="button" class="scan-suggestion-chip"
                  :data-suggestion-id="suggestion.student_id"
                  :aria-pressed="selectedStudents[selectedRowId] === suggestion.student_id"
                  :disabled="assignmentDisabled"
                  @click="applySuggestion(selectedRow, suggestion)"
                >{{ suggestionLabel(suggestion) }}</button>
              </div>
              <div v-if="!selectedRow.item.assignment_locked" class="scan-review-detail__controls">
                <StudentMatchSelect
                  v-if="selectedRow.item.back_media_url"
                  :key="selectedRow.key"
                  :model-value="selectedStudents[selectedRowId]"
                  :disabled="assignmentDisabled"
                  @update:model-value="pickStudent(selectedRowId, $event)"
                  :students="store.students"
                  :assigned="assignedLabels"
                  placeholder="姓名、学号、班级或拼音"
                  :aria-label="selectedRow.targetType === 'group' ? '重新选择学生' : '选择学生'"
                />
                <AppButton v-if="selectedRow.item.back_media_url && !otherAssignedPapers(String(selectedRow.item.id)).length" variant="secondary"
                  :disabled="!selectedStudents[String(selectedRow.item.id)] || !store.canEditDecisions || Boolean(store.busyAction)"
                  @click="saveDecision(selectedRow.targetType, String(selectedRow.item.id), 'match')">{{ selectedRow.targetType === 'group' ? '确认归属' : '匹配' }}</AppButton>
                <AppButton class="is-danger" variant="ghost" :disabled="!store.canEditDecisions || Boolean(store.busyAction)" @click="saveDecision(selectedRow.targetType, String(selectedRow.item.id), 'invalid')">标记无效</AppButton>
                <AppButton variant="ghost" :disabled="!store.canEditDecisions || Boolean(store.busyAction)" @click="saveDecision(selectedRow.targetType, String(selectedRow.item.id), 'pending')">稍后处理</AppButton>
                <AppButton v-if="lastPick?.id === selectedRowId" variant="ghost" size="small" :disabled="assignmentDisabled"
                  @click="undoPick">撤销选人</AppButton>
              </div>
              <div v-if="!selectedRow.item.assignment_locked && otherAssignedPapers(String(selectedRow.item.id)).length" class="scan-transfer" data-transfer-panel>
                <span>
                  {{ store.students.find((s) => s.id === selectedStudents[selectedRowId])?.name || '该学生' }}
                  已归属「{{ otherAssignedPapers(String(selectedRow.item.id)).map((p) => p.label).join('、') }}」。
                </span>
                <AppButton variant="secondary" :disabled="!selectedRow.item.back_media_url || !store.canEditDecisions || Boolean(store.busyAction)"
                  @click="transferMatch(selectedRow.targetType, String(selectedRow.item.id), 'pending')">改用当前卷（原卷转待处理）</AppButton>
                <AppButton class="is-danger" variant="ghost" :disabled="!store.canEditDecisions || Boolean(store.busyAction)"
                  @click="transferMatch(selectedRow.targetType, String(selectedRow.item.id), 'invalid')">原卷标无效</AppButton>
              </div>
            </div>
            <div class="scan-review-detail__image">
              <div class="scan-review-detail__toolbar">
                <div class="scan-review-source">
                  <strong>原卷预览</strong>
                  <FileText v-if="sourcePage" :size="15" aria-hidden="true" />
                  <span :title="itemSourceLabel(selectedRow.item)">{{ sourcePage }}</span>
                </div>
                <div class="scan-review-detail__pager">
                  <div class="scan-paper-index">
                    <AppIconButton label="上一份" size="small" :icon="ChevronLeft" :disabled="selectedRowIndex <= 0" @click="stepRow(-1)" />
                    <span>{{ selectedRowIndex + 1 }} / {{ filteredReviewRows.length }}</span>
                    <AppIconButton label="下一份" size="small" :icon="ChevronRight" :disabled="selectedRowIndex >= filteredReviewRows.length - 1" @click="stepRow(1)" />
                  </div>
                  <div v-if="selectedRow.item.back_media_url" class="app-segmented" role="group" aria-label="正反面">
                    <button type="button" :aria-pressed="detailSide === 'front'" @click="detailSide = 'front'">正面</button>
                    <button type="button" :aria-pressed="detailSide === 'back'" @click="detailSide = 'back'">反面</button>
                  </div>
                  <div v-if="detailImageUrl" class="scan-paper-zoom">
                    <AppIconButton label="缩小" :icon="Minus" size="small" :disabled="zoom <= 50" @click="setZoom(zoom - 10)" />
                    <button type="button" class="scan-paper-zoom__reset" title="恢复原卷宽度" aria-label="恢复原卷宽度" @click="setZoom(100)">{{ zoom }}%</button>
                    <AppIconButton label="放大" :icon="Plus" size="small" :disabled="zoom >= 200" @click="setZoom(zoom + 10)" />
                  </div>
                  <AppIconButton label="全屏查看" :icon="Maximize2" size="small" aria-haspopup="dialog" :disabled="!selectedRow.item.front_media_url"
                    @click="openViewer(selectedRow.targetType, selectedRow.item, detailSide)" />
                </div>
              </div>
              <div ref="canvas" class="scan-review-canvas" tabindex="0" role="region" aria-label="原卷预览">
                <ScanPaperImage
                  v-if="detailImageUrl"
                  :key="detailImageUrl" :zoom="zoom / 100"
                  :src="detailImageUrl"
                  :alt="`${itemSourceLabel(selectedRow.item) || '答卷'}${selectedRow.item.back_media_url ? (detailSide === 'front' ? '正面' : '反面') : ''}`"
                />
                <p v-else class="scan-review-detail__missing">暂无{{ detailSide === 'front' ? '正面' : '反面' }}图片</p>
              </div>
            </div>
          </template>
          <StatePanel v-else-if="hasQuery" compact kind="empty" title="当前列表没有符合条件的答卷">
            <template #actions><AppButton size="small" @click="reviewSearch = ''">清空搜索</AppButton></template>
          </StatePanel>
          <StatePanel v-else compact kind="empty" class="scan-review-detail__empty"
            :title="reviewFilter === 'todo' ? '当前没有需处理的答卷' : '当前筛选下没有答卷'">
            <template #actions>
              <AppButton v-if="reviewCounts.discarded && reviewFilter !== 'discarded'" size="small"
                @click="setReviewFilter('discarded')">查看已弃用答卷</AppButton>
              <AppButton v-else-if="nextNonEmptyFilter" size="small" @click="setReviewFilter(nextNonEmptyFilter)">
                查看{{ REVIEW_FILTERS.find(f => f.key === nextNonEmptyFilter)?.label }}答卷
              </AppButton>
            </template>
          </StatePanel>
        </section>
      </div>
      <StatePanel v-else-if="!preflightActive && !inputChanged" compact kind="empty"
        title="本批没有可核对的答卷" description="可在批次详情中检查答卷文件。" />
    </template>
    <AppDialog :open="batchOpen && showBatch" title="批次详情" @update:open="setBatchOpen">
      <div class="app-segmented" role="group" aria-label="批次详情分类">
        <button v-if="store.preflight" type="button" :aria-pressed="batchTab === 'overview'"
          @click="batchTab = 'overview'">预检记录</button>
        <button type="button" :aria-pressed="batchTab === 'files'"
          @click="batchTab = 'files'">答卷文件 · {{ editableUploadBatch?.file_count ?? 0 }}</button>
      </div>
      <template v-if="batchTab === 'overview' && store.preflight">
        <dl class="scan-batch-facts">
          <div>
            <dt>首次识别</dt>
            <dd>
              <template v-if="store.preflight.identity?.model_requests === 0">本机识别，未调用 AI · </template>
              自动匹配 {{ store.preflight.identity?.auto ?? store.preflight.summary.auto_matched }} 份
              <template v-if="store.preflight.identity?.needs_confirmation ?? store.preflight.summary.issues">
                · 需确认 {{ store.preflight.identity?.needs_confirmation ?? store.preflight.summary.issues }} 份
              </template>
            </dd>
          </div>
          <div>
            <dt>当前匹配</dt>
            <dd>已匹配 {{ store.preflight.summary.matched_papers }} 份，对应 {{ store.preflight.summary.unique_students }} 名学生</dd>
          </div>
          <div v-if="pendingCount || store.preflight.summary.conflicting_papers">
            <dt>待处理</dt>
            <dd>
              <span v-if="pendingCount">未决 {{ pendingCount }} 份</span>
              <span v-if="store.preflight.summary.conflicting_papers">
                冲突 {{ store.preflight.summary.conflicting_papers }} 份，涉及 {{ store.preflight.summary.conflicting_students }} 名学生
              </span>
            </dd>
          </div>
          <div v-if="store.preflight.summary.invalid_papers || store.preflight.summary.discarded_papers">
            <dt>已排除</dt>
            <dd>
              <span v-if="store.preflight.summary.invalid_papers">无效 {{ store.preflight.summary.invalid_papers }} 份</span>
              <span v-if="store.preflight.summary.discarded_papers">已弃用 {{ store.preflight.summary.discarded_papers }} 份</span>
            </dd>
          </div>
          <div v-if="store.preflight.summary.absent_candidates">
            <dt>缺考候选</dt><dd>{{ store.preflight.summary.absent_candidates }} 人</dd>
          </div>
          <div><dt>答卷图像</dt><dd>{{ store.imageSourceLabel }} · 姓名识别与 AI 批改沿用本批选择</dd></div>
          <div>
            <dt>样卷首页</dt>
            <dd>{{ preflightPageAssignment.first_page_role === 'front' ? '正面' : '反面' }}</dd>
          </div>
        </dl>
        <AppButton v-if="store.gradingRun?.allowed_actions.includes('supplement_new_matches')"
          data-action="supplement" :disabled="!store.canSupplement"
          @click="setBatchOpen(false); store.supplement()">补批新匹配的答卷</AppButton>
      </template>
      <template v-else>
        <StatePanel v-if="!editableUploadBatch?.files.length" compact kind="empty" title="本批暂无答卷文件" />
        <div v-else class="scan-file-list">
          <div v-for="file in editableUploadBatch?.files ?? []" :key="file.id">
            <span><strong>{{ file.name }}</strong><small>{{ formatBytes(file.size_bytes) }}{{ file.appended ? ' · 新增' : '' }}</small></span>
            <AppButton class="is-danger" v-if="file.appended && store.workspace?.upload_actions.removable_appended_ids.includes(file.id)"
              variant="ghost" size="small" :aria-label="`移除 ${file.name}`" :disabled="!store.canRemoveAppended(file.id)"
              @click="store.remove(file.id, true)">移除</AppButton>
          </div>
        </div>
        <div v-if="uploadFrozen && !store.replacementRecovery" class="scan-stage__actions">
          <input ref="appendInput" type="file" multiple hidden accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
            :disabled="!store.canUploadAction('append')" @change="appendFiles">
          <AppButton :disabled="!store.canUploadAction('append')" @click="appendInput?.click()">新增答卷文件</AppButton>
          <AppButton variant="secondary" :disabled="!store.canUploadAction('begin_replacement')"
            @click="setBatchOpen(false); store.beginReplacement()">替换全部答卷</AppButton>
        </div>
      </template>
    </AppDialog>
  </section>
</template>

<style scoped>
.scan-enhancement-option { display:flex; align-items:center; gap:var(--space-2); }
.scan-review-item__meta-line {
  display: flex;
  align-items: baseline;
  gap: var(--space-1);
  min-width: 0;
}
.scan-review-item__meta { min-width: 0; }
.scan-review-item__pick {
  flex: none;
  max-width: 55%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.scan-match-actions {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--space-1);
}
.scan-match-actions small { font-size: inherit; }
.scan-match-feedback {
  margin-top: var(--space-1);
  font-size: var(--font-size-caption);
  line-height: var(--line-height-body);
  min-block-size: 1lh;
  max-block-size: 4lh;
  overflow: auto;
  overflow-wrap: anywhere;
}
.scan-match-feedback p { margin: 0; }
</style>
