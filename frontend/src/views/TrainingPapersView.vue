<script setup lang="ts">
import { vContentChange } from '../lib/utils'
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '../components/design-system/AppButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import KnowledgeTrainingTabs from '../components/knowledge-training/KnowledgeTrainingTabs.vue'
import TrainingPaperDetail from '../components/training/TrainingPaperDetail.vue'
import TrainingPaperList from '../components/training/TrainingPaperList.vue'
import { trainingApi, type TrainingPaperDetail as PaperDetail, type TrainingPaperSummary } from '../api/training'
import { paperOpenPath } from '../features/training/training-papers'

const route = useRoute()
const router = useRouter()
const items = ref<TrainingPaperSummary[]>([])
const olderTotal = ref(0)
const detail = ref<PaperDetail | null>(null)
const loading = ref(true)
const detailLoading = ref(false)
const detailError = ref(false)
const busy = ref(false)
const error = ref('')
const selectedId = ref(typeof route.query.item === 'string' ? route.query.item : '')

const counts = computed(() => ({
  active: items.value.filter(p => p.group === 'needs_you' || p.group === 'waiting').length,
  done: items.value.filter(p => p.group === 'done' || p.group === 'older').length,
}))
const selected = computed(() => items.value.find(p => p.draft_id === selectedId.value) ?? null)
const emptyList = computed(() => !loading.value && !error.value && !items.value.length && !olderTotal.value)
function newPaper() { void router.push({ name: 'training', query: { mode: 'setup' } }) }

async function loadList(keepSelection = false) {
  loading.value = true
  error.value = ''
  try {
    const result = await trainingApi.listTrainingPapers()
    items.value = result.items
    olderTotal.value = result.older_total
    if (!keepSelection || !selected.value) {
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
  detail.value = null
  detailError.value = false
  detailLoading.value = Boolean(id)
  if (!id) return
  try {
    const result = await trainingApi.getTrainingPaper(id)
    if (selectedId.value === id) detail.value = result
  } catch {
    if (selectedId.value === id) detailError.value = true
  } finally {
    if (selectedId.value === id) detailLoading.value = false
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
  if (selected.value) router.push(paperOpenPath(selected.value))
}
function viewQuestions() {
  if (selected.value) router.push(paperOpenPath(selected.value, false))
}
async function loadMoreOlder() {
  const loaded = items.value.filter(p => p.group === 'older').length
  const result = await trainingApi.listTrainingPapers(loaded)
  olderTotal.value = result.older_total
  const known = new Set(items.value.map(p => p.draft_id))
  items.value = [...items.value, ...result.items.filter(p => !known.has(p.draft_id))]
}
async function dismissSelected() {
  if (!selected.value || busy.value) return
  busy.value = true
  try {
    await trainingApi.dismissPersonalizedDraft(selected.value.draft_id)
    await loadList()
  } catch {
    error.value = '移除草稿失败，请重试。'
  } finally {
    busy.value = false
  }
}
onMounted(() => { void loadList(true) })
</script>

<template>
  <section class="training-workspace knowledge-training-page tps" aria-labelledby="tps-title">
    <PageHeader title="知识与训练" title-id="tps-title" class="knowledge-training-header">
      <template v-if="items.length" #meta><span>进行中 {{ counts.active }} 份 · 已完成 {{ counts.done }} 份</span></template>
      <template #navigation><KnowledgeTrainingTabs /></template>
      <template v-if="!emptyList" #actions>
        <AppButton @click="newPaper">新建训练卷</AppButton>
      </template>
    </PageHeader>

    <StatePanel v-if="emptyList" kind="empty" title="还没有训练卷" description="选好学生和训练范围后，可以在这里查看出卷和回收进度。">
      <template #actions><AppButton variant="primary" @click="newPaper">新建训练卷</AppButton></template>
    </StatePanel>
    <div v-else class="tps__layout">
      <TrainingPaperList :items="items" :selected-id="selectedId" :older-total="olderTotal" @select="select" @load-more-older="loadMoreOlder" />
      <section v-content-change="selectedId" class="tps__detail" aria-label="训练卷详情">
        <StatePanel v-if="error" kind="error" :title="error" retry-label="重试" @retry="loadList(true)" />
        <TrainingPaperDetail v-else-if="detail" :detail="detail" :busy="busy"
          @action="openSelected" @view-questions="viewQuestions" @dismiss="dismissSelected" />
        <p v-else-if="detailLoading" class="tps__hint">正在读取…</p>
        <div v-else-if="detailError" class="tps__hint"><p>这份训练卷暂时读不出来</p><AppButton variant="secondary" @click="fetchDetail(selectedId)">重试</AppButton></div>
        <p v-else-if="loading" class="tps__hint">正在加载训练卷…</p>
        <p v-else class="tps__hint">调整左侧筛选后，可在这里查看训练卷详情。</p>
      </section>
    </div>
  </section>
</template>

<style scoped>
.tps__layout { display: flex; gap: 16px; flex: 1; min-height: 0; padding: 16px var(--knowledge-training-inset, 24px) 20px; }
.tps__detail { flex: 1; min-width: 0; border: 1px solid var(--color-border-subtle); border-radius: 12px; background: var(--color-bg-surface); display: flex; }
.tps__hint { margin: auto; font-size: 13px; color: var(--color-text-muted); }
.tps__detail > .state-panel { margin: auto; }
</style>
