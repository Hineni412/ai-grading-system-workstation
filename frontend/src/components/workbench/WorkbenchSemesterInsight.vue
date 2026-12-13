<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { TrainingOverview } from '../../api/training'
import { formatClassName } from '../../utils/class-label'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { compareFocusNodes, shortNodeName } from '../knowledge-overview/model'
import { volumeItems, nodeLocation } from '../knowledge-overview/metrics'
import WorkbenchReadIssue from './WorkbenchReadIssue.vue'

const props = defineProps<{
  overview: TrainingOverview | null; state: string; volumeId: string | null; termLabel: string
  scope: string; publicationPending?: boolean; termFailed: boolean
}>()
defineEmits<{ open: [path: string]; retry: []; chooseTerm: []; retryTerm: [] }>()
const targets = computed(() => volumeItems(props.overview?.nodes ?? []).filter(node => {
  const kind = node.target_kind ?? props.overview?.chapter_target_kinds?.[node.chapter_key] ?? props.overview?.target_kind
  if (kind === 'knowledge') return node.kind === 'topic'
  return node.kind === (kind === 'type' ? 'type' : 'skill')
}))
const targetLabel = computed(() => props.overview?.target_kind === 'type' ? '题型'
  : props.overview?.target_kind === 'knowledge' ? '知识点' : '训练目标')
const evidence = computed(() => targets.value.filter(node => node.evidence_student_count > 0))
const attention = computed(() => evidence.value
  .filter(node => node.distribution.weak + node.distribution.unsteady > 0)
  .sort((left, right) => compareFocusNodes(left, right, props.overview?.summary.priority_counts_by_target)))
const scopeLabel = computed(() => props.scope === 'all' ? '全部学生' : formatClassName(props.scope))
</script>

<template>
  <section class="workbench-panel workbench-insight" aria-labelledby="workbench-insight-title">
    <header class="workbench-panel-heading">
      <h2 id="workbench-insight-title">本学期学情</h2>
      <AppHelpTooltip v-if="volumeId && evidence.length" label="学情统计说明">
        <p>有作答证据的{{ targetLabel }}数与本册{{ targetLabel }}总数对照。</p>
        <p>需关注人数包括“明显薄弱”和“还不稳”的学生，分母为该项有作答证据的人数。</p>
        <p>优先讲评按讲评指数排序，最多显示前三项。</p>
      </AppHelpTooltip>
      <div v-if="volumeId" class="workbench-heading-actions">
        <AppButton id="workbench-insight" variant="ghost" size="small" @click="$emit('open', '/knowledge-overview')">
          查看学情<ChevronRight :size="14" aria-hidden="true" />
        </AppButton>
      </div>
    </header>
    <WorkbenchReadIssue v-if="termFailed" message="教学学期目录暂时无法读取"
      retry-label="重试读取教学学期" @retry="$emit('retryTerm')" />
    <StatePanel v-else-if="!volumeId" kind="empty" title="选定学期，查看优先讲评内容" compact>
      <template #actions><AppButton size="small" @click="$emit('chooseTerm')">选择教学学期</AppButton></template>
    </StatePanel>
    <template v-else>
      <p class="workbench-meta">{{ termLabel }} · {{ scopeLabel }}</p>
      <StatePanel v-if="(state === 'idle' || state === 'loading') && !overview" kind="loading" title="正在读取本学期学情" compact />
      <WorkbenchReadIssue v-else-if="state === 'error' || state === 'stale-error'"
        :message="overview ? '学情更新失败，显示上次结果' : '学情暂时无法读取'" :stale="!!overview"
        retry-label="重试读取本学期学情" @retry="$emit('retry')" />
      <FeedbackBanner v-else-if="publicationPending || state === 'loading'" tone="info">
        <div class="workbench-notice-body">
          <span>{{ state === 'loading' ? '正在更新，显示上次学情' : '当前显示上次学情' }}</span>
          <AppButton size="small" :loading="state === 'loading'" loading-label="正在更新学情" @click="$emit('retry')">更新学情</AppButton>
        </div>
      </FeedbackBanner>
      <template v-if="overview">
        <dl v-if="evidence.length" class="workbench-insight-stats">
          <div><dt>有证据的{{ targetLabel }}</dt><dd>{{ evidence.length }}<small>/ {{ targets.length }} 项</small></dd></div>
          <div v-if="attention.length"><dt>需关注{{ targetLabel }}</dt><dd>{{ attention.length }}<small>项</small></dd></div>
        </dl>
        <StatePanel v-if="!targets.length" kind="empty" title="本册尚未设置训练目标" compact />
        <StatePanel v-else-if="!evidence.length" kind="empty" :title="`本册${targetLabel}在当前范围还没有作答证据`" compact />
        <p v-else-if="!attention.length" class="workbench-insight-empty">已有证据的{{ targetLabel }}中，没有明显薄弱或还不稳的学生。</p>
        <template v-else>
          <h3 class="workbench-group-title">优先讲评</h3>
          <button v-for="(node, index) in attention.slice(0, 3)" :id="`workbench-target-${encodeURIComponent(node.knowledge_key)}`" :key="node.knowledge_key"
            type="button" class="workbench-target" :data-knowledge="node.knowledge_key"
            @click="$emit('open', `/knowledge-overview?focus=${encodeURIComponent(node.knowledge_key)}`)">
            <span class="workbench-target-rank" aria-hidden="true">{{ index + 1 }}</span>
            <span class="workbench-target-name"><strong class="app-action-label">{{ shortNodeName(node) }}</strong>
              <small>{{ nodeLocation(node, overview.nodes) }}</small></span>
            <span class="workbench-target-count">
              <strong>{{ node.distribution.weak + node.distribution.unsteady }}/{{ node.evidence_student_count }}</strong>
              <small>人需关注</small>
            </span>
          </button>
        </template>
        <p v-if="evidence.length" class="workbench-insight-source">依据本学期考试与已发布训练</p>
      </template>
    </template>
  </section>
</template>
