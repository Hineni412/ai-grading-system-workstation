<script setup lang="ts">
import AppHelpTooltip from '../components/design-system/AppHelpTooltip.vue'
import { ChevronDown } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, nextTick, onBeforeUnmount, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '../components/design-system/AppButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import StatusBadge from '../components/design-system/StatusBadge.vue'
import KnowledgeTrainingTabs from '../components/knowledge-training/KnowledgeTrainingTabs.vue'
import SemesterPrompt from '../components/knowledge-training/SemesterPrompt.vue'
import OverviewScopeBar from '../components/knowledge-overview/OverviewScopeBar.vue'
import StudentStandingView from '../components/knowledge-overview/StudentStandingView.vue'
import StepOverview from '../components/knowledge-overview/StepOverview.vue'
import TypeMasteryDrawer from '../components/knowledge-overview/TypeMasteryDrawer.vue'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../stores/mastery-overview'
import '../styles/knowledge-overview.css'
import '../styles/knowledge-graph.css'
const route = useRoute(), router = useRouter()
const curriculum = useCurriculumScopeStore(), store = useMasteryOverviewStore()
const overview = computed(() => store.overview)
const typeMode = computed(() => overview.value?.target_kind === 'type')
// 旧的步骤掌握链接仍能定位原来的学生、题型和步骤。
const view = computed(() => route.query.view === 'steps' || route.query.view === 'mastery' ? 'steps' : 'students')
const focus = computed(() => typeof route.query.focus === 'string' ? route.query.focus.trim() : '')
function setDrawerOpen(open: boolean) {
  if (!open && focus.value) void router.replace({ query: { ...route.query, focus: undefined }, hash: route.hash })
}
watch(() => route.query.view, value => {
  if (value !== view.value) void router.replace({ query: { ...route.query, view: view.value }, hash: route.hash })
}, { immediate: true })
const viewScroll = { students: 0, steps: 0 }
watch(view, async (current, previous) => {
  const workspace = document.getElementById('main-workspace')
  if (!workspace) return
  viewScroll[previous] = workspace.scrollTop
  await nextTick()
  workspace.scrollTop = viewScroll[current]
})
const overviewMetricNote = computed(() => view.value === 'steps'
  ? '卡点排行和溯源图按考试中有完成或独立失分记录的学生统计。学生作答只计有明确步骤依据的考试和已发布训练，同一小问只记一次。先修关系、沿用前错不计入。失分后在更晚一场完成且没有再错，记为近期改善。'
  : `学情关注显示该生本册${typeMode.value ? '题型' : '训练目标'}的档位与作答覆盖，点击表头按明显薄弱项数排序。位置和最近走势按学生视图选定的考试范围计算。`)
const keyStepStats = computed(() => store.keyStepStats)
const keyStepStatsLoading = computed(() => store.keyStepState === 'loading')
const keyStepPublicationPending = computed(() => store.keyStepPublicationPending)
const showRefreshStatus = computed(() => store.publicationPending
  || keyStepPublicationPending.value || store.keyStepState === 'error')
function refreshOverview() {
  if (store.publicationPending || store.loadState === 'error' || store.loadState === 'stale-error') {
    void store.load(curriculum.selectedVolumeId, true)
  }
  store.ensureKeySteps(curriculum.selectedVolumeId, true)
}
watch([() => curriculum.selectedVolumeId, () => store.scopeSelection], ([volume]) => {
  if (volume) store.ensureKeySteps(volume)
}, { immediate: true, flush: 'post' })
onBeforeUnmount(() => store.stopReading())
</script>
<template>
  <section class="knowledge-graph-view knowledge-overview-view knowledge-training-page"
    :class="{ 'has-standing-workspace': !!overview }" aria-labelledby="knowledge-graph-title">
    <PageHeader title="知识与训练" title-id="knowledge-graph-title" class="knowledge-training-header">
      <template #navigation><KnowledgeTrainingTabs /></template>
      <template v-if="overview && curriculum.selectedVolumeId" #feedback>
        <FeedbackBanner
          v-if="store.loadState === 'stale-error'"
          tone="warning"
          title="当前显示上次成功读取的结果，最新内容暂时无法确认。"
          action-label="重新加载"
          @action="refreshOverview"
        />
      </template>
    </PageHeader>
    <OverviewScopeBar v-if="curriculum.selectedVolumeId" :weak-share-note="overviewMetricNote">
      <AppHelpTooltip v-if="overview?.warnings.length" class="overview-data-notes" :label="`数据说明（${overview.warnings.length}）`"><ul><li v-for="warning in overview.warnings" :key="warning">{{ warning }}</li></ul></AppHelpTooltip>
      <template #scope-status>
        <div v-if="overview && showRefreshStatus && store.loadState !== 'stale-error'" class="overview-refresh-status">
          <PopoverRoot>
            <PopoverTrigger type="button" class="overview-refresh-trigger" aria-label="查看学情更新说明">
              <StatusBadge tone="info" :label="store.publicationPending || keyStepPublicationPending ? '待更新' : '统计暂不可用'" aria-hidden="true" />
              <ChevronDown :size="13" aria-hidden="true" />
            </PopoverTrigger>
            <PopoverPortal>
              <PopoverContent class="overview-refresh-popover app-notice-detail fx-popover" data-tone="info"
                align="start" :side-offset="6" :collision-padding="12" aria-label="学情刷新说明">
                <p>{{ store.publicationPending || keyStepPublicationPending ? '发布后会更新，也可以手动更新学情。' : '关键步骤统计暂时无法读取，可以重试。' }}</p>
                <AppButton variant="secondary" size="small" :disabled="store.loadState === 'loading' || keyStepStatsLoading" @click="refreshOverview">更新学情</AppButton>
              </PopoverContent>
            </PopoverPortal>
          </PopoverRoot>
          <span v-if="store.publicationPending || keyStepPublicationPending" role="status">{{ store.publicationPending ? '当前显示上次结果' : keyStepStats ? '关键步骤显示上次结果' : '等待关键步骤统计发布' }}</span>
        </div>
      </template>
      <div v-if="overview" class="overview-view-switch">
        <div class="app-segmented" role="group" aria-label="学情视图">
          <button type="button" :aria-pressed="view === 'students'" :class="{ 'is-active': view === 'students' }" @click="router.replace({ name: 'knowledge-overview', query: { view: 'students' } })">看学生</button>
          <button type="button" :aria-pressed="view === 'steps'" :class="{ 'is-active': view === 'steps' }" @click="router.replace({ name: 'knowledge-overview', query: { view: 'steps' } })">看卡点</button>
        </div>
      </div>
    </OverviewScopeBar>

    <SemesterPrompt v-if="!curriculum.selectedVolumeId" />
    <StatePanel v-else-if="store.loadState === 'loading' && !overview" kind="loading" title="正在汇总本学期掌握度…" />
    <StatePanel
      v-else-if="store.loadState === 'error'"
      kind="error"
      :title="store.errorMessage || '学情暂时无法读取'"
      retry-label="重新加载"
      @retry="refreshOverview"
    />
    <template v-if="overview && curriculum.selectedVolumeId">
      <KeepAlive>
        <StudentStandingView v-if="view === 'students'" :overview="overview" :stuck-counts="keyStepStats?.student_stuck_counts ?? null" />
      </KeepAlive>

      <template v-if="view !== 'students'">
        <StepOverview v-if="keyStepStats" :stats="keyStepStats" :volume="curriculum.selectedVolumeId" :overview="overview" />
        <StatePanel v-else-if="store.keyStepState === 'error'" kind="error" title="卡点统计读取失败" retry-label="重新读取" @retry="refreshOverview" />
        <StatePanel v-else-if="keyStepStatsLoading || keyStepPublicationPending" kind="loading" title="正在汇总本学期卡点…" />
        <StatePanel v-else kind="empty" title="当前范围暂无关键步骤记录" />
      </template>

    </template>
    <TypeMasteryDrawer :open="!!focus" :target-key="focus" :volume-id="curriculum.selectedVolumeId"
      origin="overview" @update:open="setDrawerOpen" />
  </section>
</template>
