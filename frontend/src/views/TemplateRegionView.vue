<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { LoaderCircle } from '@lucide/vue'

import TemplateRegionEditor from '../components/template-regions/TemplateRegionEditor.vue'
import TemplateUploadPanel from '../components/template-regions/TemplateUploadPanel.vue'
import ConfigStageRail from '../components/config/ConfigStageRail.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import AppButton from '../components/design-system/AppButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import BackButton from '../components/design-system/BackButton.vue'
import { fetchScoreImportState } from '../api/score-import'
import { useConfirm } from '../composables/useConfirm'
import { useSessionStore } from '../stores/session'
import { useTemplateRegionStore } from '../stores/template-regions'
import type { PageRole, UploadPageRole } from '../api/template-regions'
import '../styles/template-regions.css'

const route = useRoute()
const router = useRouter()
const store = useTemplateRegionStore()
const sessionStore = useSessionStore()
const { confirm } = useConfirm()
const routeSessionId = computed(() => Number(route.params.sessionId))
const examName = computed(() => sessionStore.sessions.find(session => session.id === routeSessionId.value)?.name)
const isImportSession = ref(false)
const checkingSession = ref(true)
const resettingDraft = ref(false)
const resetError = ref(false)
const finishing = ref(false)
const committing = ref(false)
const retryingSnapshot = ref(false)
const draftSaveLabel = computed(() => store.draftSyncPending ? '草稿页序待同步'
  : store.snapshotPending ? (store.hasUnsavedEdits ? '本页修改待保存' : '确认快照待补写')
  : store.saveState === 'saving' ? '正在保存草稿…'
  : store.saveState === 'saved' && !store.hasUnsavedWork ? '草稿已保存'
    : ['error', 'conflict'].includes(store.saveState) ? '草稿尚未保存'
      : store.hasUnsavedWork ? '有未保存的更改' : '按原图像素记录')
const focusLayout = computed(() => !checkingSession.value && !isImportSession.value && store.workspace !== null && store.editorReady)
let mainWorkspace: HTMLElement | null = null

function syncFocusLayout(enabled: boolean): void {
  mainWorkspace ??= document.getElementById('main-workspace')
  if (enabled && mainWorkspace) {
    mainWorkspace.scrollTop = 0
    mainWorkspace.scrollLeft = 0
  }
  mainWorkspace?.classList.toggle('main-workspace--template-focus', enabled)
}

function pageStats(page: PageRole) {
  const regions = store.editorState.regions.filter((item) => item.page === page)
  const invalidBindings = new Set(store.workspace?.issues
    .filter((issue) => issue.code === 'unknown_question_id').map((issue) => issue.region_uuid))
  const bound = regions.filter((item) => item.mapped_question_id !== null
    && !invalidBindings.has(item.region_uuid)).length
  const regionIds = new Set(regions.map((item) => item.region_uuid))
  const issues = store.workspace?.issues.filter((item) => item.region_uuid !== null
    && regionIds.has(item.region_uuid)).length ?? 0
  return { total: regions.length, bound, pending: regions.length - bound, issues }
}
const pageCounts = computed(() => ({ front: pageStats('front'), back: pageStats('back') }))
const commitSummary = computed(() => {
  const total = pageCounts.value.front.total + pageCounts.value.back.total
  const bound = pageCounts.value.front.bound + pageCounts.value.back.bound
  const missing = store.missingQuestionIds.map((id) => id === '__student_name__' ? '姓名区' : id)
  const missingSummary = missing.length ? `仍未框：${missing.join('、')}。未框题目不会被批改。` : ''
  return `正面 ${pageCounts.value.front.total} 框，反面 ${pageCounts.value.back.total} 框；已绑定 ${bound} 框，待处理 ${total - bound} 框，校验问题 ${store.workspace?.issues.length ?? 0} 项。${missingSummary}`
})
const missingLabels = computed(() => store.missingQuestionIds
  .map((id) => id === '__student_name__' ? '姓名区' : id).join('、'))
const autoProcessing = computed(() => store.autoProposalState === 'loading')
const showAutoFeedback = computed(() => store.editorReady && !store.readOnly
  && Boolean(autoProcessing.value || store.autoProposalMessage || missingLabels.value))
const autoFeedbackTone = computed(() => {
  if (autoProcessing.value) return 'info'
  if (store.autoProposalState === 'error') return 'error'
  if (missingLabels.value) return 'warning'
  return store.autoProposalState === 'ready' ? 'success' : 'info'
})

async function regenerate(): Promise<void> {
  if (store.editorState.regions.length > 0 || store.workspace?.draft.status === 'compatible') {
    if (!await confirm({
      title: '重新自动框题？',
      message: '将替换当前草稿中的全部题框。',
      confirmLabel: '重新框题',
      danger: true,
    })) return
  }
  void store.autoPropose()
}

let requestId = 0
async function loadRoute(): Promise<void> {
  const request = ++requestId
  const id = routeSessionId.value
  if (!Number.isSafeInteger(id) || id <= 0) return
  checkingSession.value = true
  resetError.value = false
  let kind: string | undefined = sessionStore.sessions.find(session => session.id === id)?.kind
  try {
    kind = (await fetchScoreImportState(id)).kind
  } catch { /* 继续用考试列表中已读取的考试方式判断。 */ }
  if (request !== requestId || routeSessionId.value !== id) return
  isImportSession.value = kind === 'zhixue_import'
  checkingSession.value = false
  if (!isImportSession.value) await store.load(id)
}

async function resetDraft(fromFormal: boolean): Promise<void> {
  if (resettingDraft.value || store.assignmentBusy || store.snapshotPending) return
  const id = routeSessionId.value
  resettingDraft.value = true
  resetError.value = false
  try {
    if (fromFormal) await store.restartFromFormal()
    else await store.discardDraft()
  } catch {
    if (id === routeSessionId.value) resetError.value = true
  } finally {
    resettingDraft.value = false
  }
}
async function finish(): Promise<void> {
  if (finishing.value || store.assignmentBusy || store.hasBindingIssues || store.autoProposalState === 'loading') return
  finishing.value = true
  try {
    if (!await confirm({ title: '保存为正式版本？', message: commitSummary.value, confirmLabel: '保存' })) return
    committing.value = true
    const result = await store.commit()
    if (result?.committed && !result.snapshot_pending && store.templateReady) await openGradingRun()
  } finally {
    committing.value = false
    finishing.value = false
  }
}
async function reloadServerDraft(): Promise<void> {
  if (store.hasUnsavedWork && !await confirm({
    title: '读取服务器草稿？',
    message: '当前页面尚未保存的画框将被替换，请确认已保留需要的改动。',
    confirmLabel: '读取服务器草稿', danger: true,
  })) return
  await store.load(routeSessionId.value)
}
async function retrySnapshotAndContinue(): Promise<void> {
  if (retryingSnapshot.value) return
  retryingSnapshot.value = true
  try {
    if (await store.retrySnapshot()) await openGradingRun()
  } finally {
    retryingSnapshot.value = false
  }
}
async function openGradingRun(): Promise<void> {
  const id = routeSessionId.value
  if (!Number.isSafeInteger(id) || id <= 0) return
  await router.push(`/sessions/${id}/grading-run`)
}
function selectStage(stage: 'draft' | 'source' | 'generation' | 'editor' | 'template' | 'import'): void {
  if (stage === 'template') return
  if (stage === 'import') {
    void router.push(`/sessions/${routeSessionId.value}/import`)
    return
  }
  void router.push({ path: '/sessions', query: { stage } })
}
async function replaceTemplate(file: File, role: UploadPageRole): Promise<void> {
  const sessionId = store.sessionId
  if (role === 'auto' && store.workspace && !await confirm({
    title: '继续上传新样卷？',
    message: '替换样卷后，旧草稿不会自动套用到新样卷。',
    confirmLabel: '继续上传',
    danger: true,
  })) return
  if (sessionId === store.sessionId) void store.upload(file, role)
}
async function confirmLeave(): Promise<boolean> {
  return !store.hasUnsavedWork || await confirm({
    title: '离开画框页面？',
    message: '当前画框或上传状态尚未安全保存。',
    confirmLabel: '离开',
    danger: true,
  })
}
function beforeUnload(event: BeforeUnloadEvent): void {
  if (!store.hasUnsavedWork) return
  event.preventDefault()
  event.returnValue = ''
}

onMounted(() => {
  loadRoute()
  syncFocusLayout(focusLayout.value)
  window.addEventListener('beforeunload', beforeUnload)
})
onBeforeUnmount(() => {
  requestId++
  store.cancelAutoProposal()
  mainWorkspace?.classList.remove('main-workspace--template-focus')
  window.removeEventListener('beforeunload', beforeUnload)
})
onBeforeRouteLeave(() => confirmLeave())
watch(routeSessionId, loadRoute)
watch(focusLayout, syncFocusLayout, { flush: 'post' })
</script>

<template>
  <article class="template-regions-view" :class="{ 'is-focus-layout': focusLayout }">
    <PageHeader title="样卷题框" class="template-regions-view__header">
      <template #back><BackButton label="考试配置" to="/sessions" /></template>
      <template v-if="examName" #meta><span class="page-header__text template-regions-view__exam" :title="examName">{{ examName }}</span></template>
      <template v-if="!checkingSession" #actions>
        <ConfigStageRail
          phase="editor"
          active-stage="template"
          :session-ready="true"
          :source-ready="store.scoringConfigured"
          :generation-submitted="store.scoringConfigured"
          :editor-ready="store.scoringConfigured"
          :template-present="store.workspace !== null"
          :template-ready="store.templateReady"
          :import-session="isImportSession"
          @select="selectStage"
        />
      </template>
    </PageHeader>

    <StatePanel v-if="checkingSession || (!isImportSession && store.loadState === 'loading')"
      kind="loading" title="正在读取样卷工作区…" />
    <StatePanel
      v-else-if="isImportSession"
      kind="empty"
      title="这是智学网成绩导入考试"
      description="这场考试通过上传智学网成绩表录入成绩，不需要标定样卷题框。"
    >
      <template #actions>
        <AppButton variant="primary" @click="selectStage('import')">去导入成绩</AppButton>
      </template>
    </StatePanel>
    <StatePanel v-else-if="store.loadState === 'error'" kind="error"
      :title="store.errorMessage || '样卷工作区暂时无法读取'" retry-label="重新读取" @retry="loadRoute" />
    <section v-else-if="store.workspace && !isImportSession" class="template-regions-view__workspace">
      <div class="template-regions-view__ruler" :data-state="store.templateReady && store.readOnly ? 'confirmed' : 'draft'">
        <strong>{{ store.snapshotPending ? '正式题框 · 待完成确认' : !store.editorReady ? '待处理草稿' : store.readOnly ? '正式版本 · 只读' : '草稿标定中' }}</strong>
        <span v-if="store.editorReady && !store.readOnly" role="status">{{ draftSaveLabel }}</span>
        <div class="template-regions-view__messages app-notice-group">
          <FeedbackBanner v-if="resetError" tone="error" description="旧草稿处理结果暂时无法确认，请重新读取样卷工作区核对。"
            action-label="重新读取" @action="loadRoute" />
          <FeedbackBanner v-if="store.hasBindingIssues && store.editorReady && !store.readOnly" tone="warning"
            description="题框与本场题号不一致。打开「题框列表」，核对标为异常的映射后再完成标定。" />
          <FeedbackBanner v-if="store.saveState === 'error'" tone="error"
            :title="store.errorMessage || '草稿尚未保存'" description="请保留当前页面，重试保存草稿。"
            action-label="重试保存草稿" @action="store.flushDraft" />
          <FeedbackBanner v-if="showAutoFeedback" :tone="autoFeedbackTone" class="template-regions-view__auto">
            <div class="template-regions-view__auto-line">
              <template v-if="autoProcessing">
                <LoaderCircle class="template-regions-view__spinner animate-spin motion-reduce:animate-none" aria-hidden="true" />
                <strong>正在自动框题</strong>
                <span class="template-regions-view__auto-detail">识别两面的题号和姓名区</span>
                <AppButton type="button" variant="ghost" size="small" aria-label="取消自动框题"
                  @click="store.cancelAutoProposal">取消</AppButton>
              </template>
              <template v-else>
                <strong>{{ store.autoProposalMessage || '题框待补齐' }}</strong>
                <AppButton type="button" variant="secondary" size="small" :disabled="!store.canAutoPropose"
                  @click="regenerate">重新自动框题</AppButton>
              </template>
            </div>
            <p v-if="!autoProcessing && missingLabels" class="template-regions-view__auto-detail">未框 {{ missingLabels }}。请补框，未框题目不会被批改。</p>
          </FeedbackBanner>
          <FeedbackBanner v-if="store.errorMessage && !['error', 'conflict'].includes(store.saveState)" role="alert" tone="error" :description="store.errorMessage" />
          <FeedbackBanner v-if="store.draftSyncPending" role="alert" tone="warning"
            :description="store.workspace.draft.reason ?? '样卷正反面已交换，请继续同步草稿。'" />
          <FeedbackBanner v-if="store.saveState === 'conflict'" role="alert" tone="error" :title="store.errorMessage" description="自动保存已暂停，当前画框仍保留在本页；读取服务器草稿前会再次确认。" action-label="读取服务器草稿" @action="reloadServerDraft" />
          <FeedbackBanner v-if="store.draftChoiceRequired && !store.assignmentBusy" role="status" tone="info"
            title="发现上次未完成的草稿" :description="store.workspace.draft.needs_template_check
              ? '请先继续草稿，核对题框在当前样卷上的位置，再标定或交换正反面。' : '可继续上次保存的题框。'">
            <div class="template-regions-view__choice-actions">
              <AppButton type="button" variant="primary" :disabled="resettingDraft || resetError" @click="store.continueDraft">继续上次草稿</AppButton>
              <AppButton type="button" :disabled="resetError" :loading="resettingDraft" @click="resetDraft(true)">从已确认题框重新开始</AppButton>
              <span>重新开始会丢弃上次草稿。</span>
            </div>
          </FeedbackBanner>
          <FeedbackBanner v-if="store.workspace.draft.status === 'incompatible' || store.workspace.draft.status === 'corrupt'"
            role="alert" tone="error" :description="store.workspace.draft.reason ?? '草稿暂时无法读取，原文件已保留。'"
          >
            <AppButton class="is-danger justify-self-start" variant="ghost" size="small" :loading="resettingDraft"
              :disabled="resetError || store.assignmentBusy || store.snapshotPending" @click="resetDraft(false)">丢弃旧草稿</AppButton>
          </FeedbackBanner>
        </div>
        <ul v-if="store.editorReady" class="template-regions-view__faces" aria-label="正反面题框状态">
          <li v-for="(counts, page) in pageCounts" :key="page">
            {{ page === 'front' ? '正面' : '反面' }} {{ counts.total }} 框
            <span v-if="counts.pending"> · 待绑定 {{ counts.pending }}</span>
            <span v-if="counts.issues"> · 异常 {{ counts.issues }}</span>
          </li>
        </ul>
      </div>
      <TemplateUploadPanel
        :template="store.workspace.template"
        :status="store.uploadState"
        :error-message="store.uploadError"
        :assignment-status="store.assignmentState"
        :draft-sync-pending="store.draftSyncPending"
        :assignment-needs-retry="store.assignmentNeedsRetry"
        :snapshot-pending="store.snapshotPending"
        @choose="store.clearUploadFeedback"
        @upload="replaceTemplate"
        @assign="store.assignFirstPageRole"
      >
        <template #actions>
          <AppButton v-if="store.editorReady && !store.readOnly && !showAutoFeedback"
            type="button" variant="secondary" size="small" :disabled="!store.canAutoPropose"
            @click="regenerate">重新自动框题</AppButton>
        </template>
      </TemplateUploadPanel>
      <TemplateRegionEditor
        v-if="store.editorReady"
        :key="store.editorEpoch"
        :class="{ 'template-region-editor--locked': store.readOnly }"
        :model-value="store.editorState"
        :images="store.workspace.template.pages"
        :manual-question-options="store.workspace.manual_question_options"
        :automatic-candidates="store.workspace.automatic_candidates"
        :issues="store.workspace.issues"
        :read-only="store.readOnly || committing || store.assignmentBusy"
        :finish-disabled="committing || store.hasBindingIssues || store.autoProposalState === 'loading' || store.saveState === 'conflict'"
        :active-page="store.editorState.active_page"
        :save-status="committing ? '正在确认题框…' : store.readOnly && !store.snapshotPending ? '正式版本' : draftSaveLabel"
        @update:model-value="store.updateEditor"
        @finish="finish"
      />
      <div v-if="store.snapshotPending" class="template-regions-view__snapshot app-notice">
        <p>{{ store.hasUnsavedEdits
          ? '本页修改尚未保存。补写上一次确认快照后，系统会尝试继续保存本页草稿。'
          : '题框已写入正式版本。请补写确认快照后继续批改。' }}</p>
        <AppButton type="button" variant="secondary" :loading="retryingSnapshot" loading-label="正在补写确认快照" @click="retrySnapshotAndContinue">重试生成确认快照</AppButton>
      </div>
      <div v-else-if="store.readOnly && store.editorReady" class="template-regions-view__snapshot template-regions-view__snapshot--confirmed app-notice">
        <p>正式题框已确认。</p>
        <AppButton type="button" size="small" :disabled="store.assignmentBusy" @click="store.startEditingConfirmed">重新编辑题框草稿</AppButton>
        <AppButton v-if="store.templateReady" variant="primary" :disabled="store.assignmentBusy || store.hasUnsavedWork"
          @click="openGradingRun">去考试批改</AppButton>
      </div>
    </section>
    <StatePanel v-else-if="!store.scoringConfigured" kind="empty" title="请先完成评分依据"
      description="样卷题框需要使用本场题号。请先在考试配置中保存评分依据。">
      <template #actions><AppButton variant="primary" @click="router.push('/sessions')">返回考试配置</AppButton></template>
    </StatePanel>
    <TemplateUploadPanel v-else :template="null" :status="store.uploadState" :error-message="store.uploadError"
      @choose="store.clearUploadFeedback" @upload="replaceTemplate" />
  </article>
</template>
