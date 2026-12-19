<script setup lang="ts">
import { vContentChange } from '../lib/utils'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '../components/design-system/AppButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import { useConfirm } from '../composables/useConfirm'
import { clearPaperDraftSession, loadPaperDraftSession } from '../features/training/paper-draft-session'
import KnowledgeTrainingTabs from '../components/knowledge-training/KnowledgeTrainingTabs.vue'
import TrainingPaperDetail from '../components/training/TrainingPaperDetail.vue'
import TrainingPaperList from '../components/training/TrainingPaperList.vue'
import { trainingApi, type TrainingPaperDetail as PaperDetail, type TrainingPaperSummary } from '../api/training'
import { paperOpenPath } from '../features/training/training-papers'

const route = useRoute()
const TrainingFollowList = defineAsyncComponent(() => import('../components/training/TrainingFollowList.vue'))
const followSession = computed(() => {
  const id = typeof route.query.follow === 'string' ? Number(route.query.follow) : 0
  return Number.isSafeInteger(id) && id > 0 ? id : null
})
const router = useRouter()
const { confirm } = useConfirm()
const list = ref<InstanceType<typeof TrainingPaperList> | null>(null)
const items = ref<TrainingPaperSummary[]>([])
const olderTotal = ref(0)
const detail = ref<PaperDetail | null>(null)
const loading = ref(true)
const detailLoading = ref(false)
const detailError = ref(false)
const dismissingId = ref('')
const dismissError = ref('')
const loadingMore = ref(false)
const moreError = ref(false)
let detailRequest: AbortController | undefined
const listRequest = new AbortController()
const error = ref('')
const selectedId = ref(typeof route.query.item === 'string' ? route.query.item : '')

const counts = computed(() => ({
  active: items.value.filter(p => p.group === 'needs_you' || p.group === 'waiting').length,
  done: items.value.filter(p => p.group === 'done').length,
}))
const selected = computed(() => items.value.find(p => p.draft_id === selectedId.value) ?? null)
const emptyList = computed(() => !loading.value && !error.value && !items.value.length && !olderTotal.value)
function newPaper() { void router.push({ name: 'training', query: { mode: 'setup' } }) }

async function loadList() {
  loading.value = true
  error.value = ''
  try {
    const result = await trainingApi.listTrainingPapers(0, listRequest.signal)
    items.value = result.items
    olderTotal.value = result.older_total
    if (!selected.value && !selectedId.value) {
      const first = items.value.find(p => p.group === 'needs_you')
        ?? items.value.find(p => p.group === 'waiting')
        ?? items.value[0]
      selectedId.value = first?.draft_id ?? ''
    }
  } catch {
    error.value = '训练卷列表加载失败，请重试。'
  } finally {
    loading.value = false
  }
}
async function fetchDetail(id: string) {
  detailRequest?.abort()
  detail.value = null
  detailError.value = false
  detailLoading.value = Boolean(id)
  if (!id) return
  const request = new AbortController()
  detailRequest = request
  try {
    const result = await trainingApi.getTrainingPaper(id, request.signal)
    if (!request.signal.aborted && selectedId.value === id) detail.value = result
  } catch {
    if (!request.signal.aborted && selectedId.value === id) detailError.value = true
  } finally {
    if (!request.signal.aborted && selectedId.value === id) detailLoading.value = false
  }
}
watch(selectedId, id => { void fetchDetail(id) }, { immediate: true })
watch(() => route.query.item, v => {
  if (typeof v === 'string' && v !== selectedId.value) selectedId.value = v
})
async function select(id: string, button?: HTMLButtonElement) {
  selectedId.value = id
  const item = id || undefined
  if (route.query.item === item) return
  await router.replace({ query: { ...route.query, item } })
  await nextTick()
  if (selectedId.value === id && button?.isConnected && document.activeElement?.id === 'tps-title') {
    button.focus({ preventScroll: true })
  }
}
function openSelected() {
  if (detail.value) router.push(paperOpenPath(detail.value.summary))
}
function viewQuestions() {
  if (detail.value) router.push(paperOpenPath(detail.value.summary, false))
}
async function loadMoreOlder() {
  if (loadingMore.value || loading.value || dismissingId.value) return
  moreError.value = false
  loadingMore.value = true
  const loaded = items.value.filter(p => p.group === 'older').length
  try {
    const result = await trainingApi.listTrainingPapers(loaded, listRequest.signal)
    olderTotal.value = result.older_total
    const known = new Set(items.value.map(p => p.draft_id))
    items.value = [...items.value, ...result.items.filter(p => !known.has(p.draft_id))]
  } catch {
    moreError.value = true
  } finally {
    loadingMore.value = false
  }
}
async function dismissSelected() {
  const paper = detail.value?.summary
  if (!paper || dismissingId.value || loadingMore.value || paper.counts.printed) return
  const label = paper.stage === 'exported' ? '从列表移除' : '放弃草稿'
  const confirmed = await confirm({
    title: label, message: `《${paper.title}》将从训练卷列表隐藏，且不再自动恢复。出卷设置保留。`,
    confirmLabel: label, danger: true,
  })
  const id = paper.draft_id
  if (!confirmed || selectedId.value !== id || listRequest.signal.aborted || dismissingId.value) return
  dismissError.value = ''
  dismissingId.value = id
  try {
    await trainingApi.dismissPersonalizedDraft(id)
    if (loadPaperDraftSession()?.draftId === id) clearPaperDraftSession()
    if (listRequest.signal.aborted) return
    const next = list.value?.neighbor(id)
    items.value = items.value.filter(item => item.draft_id !== id)
    if (paper.group === 'older') olderTotal.value = Math.max(0, olderTotal.value - 1)
    if (selectedId.value === id) void select(next ?? '')
  } catch {
    dismissError.value = `暂未确认《${paper.title}》已移除。草稿和恢复入口仍保留，请核对后重试。`
  } finally {
    dismissingId.value = ''
  }
}
watch(followSession, id => { if (!id) void loadList() }, { immediate: true })
onBeforeUnmount(() => { listRequest.abort(); detailRequest?.abort() })
</script>

<template>
  <section class="training-workspace knowledge-training-page tps" aria-labelledby="tps-title">
    <PageHeader title="知识与训练" title-id="tps-title" class="knowledge-training-header">
      <template v-if="!followSession && items.length" #meta>
        <span v-if="counts.active">进行中 {{ counts.active }} 份</span>
        <span v-if="counts.done">已完成 {{ counts.done }} 份</span>
        <span v-if="olderTotal">更早 {{ olderTotal }} 份</span>
      </template>
      <template #navigation><KnowledgeTrainingTabs /></template>
      <template v-if="!emptyList" #actions>
        <AppButton @click="newPaper">新建训练卷</AppButton>
      </template>
      <template #feedback>
        <FeedbackBanner v-if="dismissError" tone="error" :description="dismissError" />
      </template>
    </PageHeader>
    <TrainingFollowList v-if="followSession" :session="followSession" />
    <StatePanel v-else-if="loading" kind="loading" title="正在读取训练卷列表…" />
    <StatePanel v-else-if="error" kind="error" :title="error" retry-label="重试" @retry="loadList" />
    <StatePanel v-else-if="emptyList" kind="empty" title="还没有训练卷" description="新建训练卷后，可查看出卷和回收进度。">
      <template #actions><AppButton variant="primary" @click="newPaper">新建训练卷</AppButton></template>
    </StatePanel>
    <div v-else class="tps__layout">
      <TrainingPaperList ref="list" :items="items" :selected-id="selectedId" :older-total="olderTotal"
        :loading-more="loadingMore" :more-error="moreError" :dismissing="!!dismissingId" @select="select" @load-more-older="loadMoreOlder" />
      <section v-content-change="selectedId" class="tps__detail" aria-label="训练卷详情">
        <TrainingPaperDetail v-if="detail" :detail="detail" :busy="dismissingId === selectedId" :disable-dismiss="!!dismissingId || loadingMore"
          @action="openSelected" @view-questions="viewQuestions" @dismiss="dismissSelected" />
        <StatePanel v-else-if="detailLoading" compact kind="loading" title="正在读取训练卷详情…" />
        <StatePanel v-else-if="detailError" compact kind="error" title="训练卷详情读取失败" retry-label="重试" @retry="fetchDetail(selectedId)" />
        <StatePanel v-else compact kind="empty" title="选择训练卷或讲义查看详情" />
      </section>
    </div>
  </section>
</template>

<style scoped>
.training-workspace.tps { display: flex; flex-direction: column; height: 100%; min-height: 480px; gap: var(--page-inset-top); padding-bottom: var(--page-inset-bottom); }
.tps > :not(.page-header, .page-header__sentinel) { margin-inline: var(--page-inset-x); }
.tps__layout { display: flex; gap: var(--space-3); flex: 1; min-height: 0; }
.tps__detail { flex: 1; min-width: 0; border: 1px solid var(--color-border-default); border-radius: var(--radius-panel); background: var(--color-bg-surface); display: flex; }
.tps__detail > .state-panel { margin: auto; }
</style>
