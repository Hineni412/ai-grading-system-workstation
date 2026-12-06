<script setup lang="ts">
import { ChevronRight, List } from '@lucide/vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref, watch } from 'vue'
import type { QuestionBankFacets } from '../../api/question-bank'
import type { TrainingOverviewDistribution, TrainingOverviewNode } from '../../api/training'
import type { useMasteryOverviewStore } from '../../stores/mastery-overview'
import { selectedSections, type Chapters } from './question-tag-filters'
import { rateBand } from '../knowledge-overview/metrics'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import OverviewTierBar from '../knowledge-overview/OverviewTierBar.vue'

const props = defineProps<{
  chapters: Chapters
  counts: QuestionBankFacets['primary_sections'] | null
  selection: string[]
  error: string
  overviewNodes: TrainingOverviewNode[]
  overviewState: ReturnType<typeof useMasteryOverviewStore>['loadState']
}>()
const emit = defineEmits<{ exclusive: [id: string]; toggle: [id: string]; all: []; retry: [] }>()
const expanded = ref(new Set<string>())
const counts = computed(() => new Map((props.counts ?? []).map(item => [item.value, item.count])))
const countsReady = computed(() => props.counts !== null && !props.error)
const overviewReadable = computed(() => props.overviewState === 'ready' || props.overviewState === 'stale-error')
const overviewNodes = computed(() => new Map(props.overviewNodes
  .filter(node => node.kind === 'chapter' || node.kind === 'section')
  .map(node => [node.knowledge_key, node])))
interface ChapterStat {
  band: ReturnType<typeof rateBand>
  rate: string
  need: number
  title: string
  distribution: TrainingOverviewDistribution
}
function stat(id: string): ChapterStat | null {
  if (!overviewReadable.value) return null
  const node = overviewNodes.value.get(id)
  if (!node || !node.evidence_student_count) return null
  const percent = node.group_mastery === null ? null : `${Math.round(node.group_mastery * 100)}%`
  const { weak, unsteady, stable, insufficient } = node.distribution
  return {
    band: rateBand(node.group_mastery),
    rate: percent ?? '—',
    need: weak + unsteady,
    title: `${percent ? `掌握度 ${percent}` : '掌握度待定'} · 明显薄弱 ${weak} 人 · 还不稳 ${unsteady} 人 · 较稳定 ${stable} 人 · 证据不足 ${insufficient} 人 · 有证据 ${node.evidence_student_count} 人`,
    distribution: node.distribution,
  }
}
const sections = computed(() => selectedSections(props.chapters, props.selection))
const ownIds = computed(() => new Set(props.chapters.flatMap(chapter => chapter.sections.map(section => section.id))))
const chapterCount = (chapter: Chapters[number]) => chapter.sections.reduce((total, section) => total + (counts.value.get(section.id) ?? 0), 0)
const total = computed(() => (props.counts ?? []).reduce((sum, item) => sum + item.count, 0))
const rows = computed(() => props.chapters.map(chapter => ({
  ...chapter,
  mastery: stat(chapter.id),
  sections: chapter.sections.map(section => ({ ...section, mastery: stat(section.id) })),
})))
const other = computed(() => (props.counts ?? []).filter(item => !ownIds.value.has(item.value)).reduce((total, item) => total + item.count, 0))
const checked = (chapter: Chapters[number]) => props.selection.includes(chapter.id) || (chapter.sections.length > 0 && chapter.sections.every(section => sections.value.has(section.id)))
const partial = (chapter: Chapters[number]) => !checked(chapter) && chapter.sections.some(section => sections.value.has(section.id))
function toggleOpen(id: string) {
  const next = new Set(expanded.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expanded.value = next
}
watch(() => props.selection, () => {
  for (const chapter of props.chapters) if (props.selection.includes(chapter.id) || chapter.sections.some(section => props.selection.includes(section.id))) expanded.value.add(chapter.id)
}, { immediate: true })
</script>

<template>
  <div class="qb-chapter-header">
    <div class="qb-chapter-heading">
      <h2>章节</h2>
      <AppHelpTooltip label="章节题数与学情">
        <ul>
          <li><b>题数</b>　按筛选结果中每道题的主考小节计数。点章节名单选，勾选可多选。</li>
          <li><b>学情</b>　统计所选学生本学期的考试和已发布训练。题目筛选只改变题数。</li>
          <li><b>图例</b>　百分比为群体掌握度，色条为四档学生人数。明显薄弱和还不稳都计入需关注。无色条表示暂无作答证据。</li>
        </ul>
        <div class="qb-chapter-legend" aria-label="章节学情分档">
          <span class="qb-tier-key is-weak">明显薄弱</span><span class="qb-tier-key is-unsteady">还不稳</span>
          <span class="qb-tier-key is-stable">较稳定</span><span class="qb-tier-key is-insufficient">证据不足</span>
        </div>
      </AppHelpTooltip>
    </div>
    <slot name="scope" />
  </div>
  <div v-if="error" class="qb-count-error" role="status">题数暂时无法读取 <AppButton size="small" variant="secondary" @click="emit('retry')">重试</AppButton></div>
  <div class="qb-chapter-lead">
    <button type="button" class="qb-chapter-all" :aria-pressed="!selection.length" @click="emit('all')">
      <List :size="16" aria-hidden="true" /> <span>全部章节</span><small v-if="countsReady">{{ total }} 题</small>
    </button>
    <small class="qb-chapter-column">主考题数</small>
  </div>
  <nav class="qb-chapter-options" aria-label="章节范围">
    <div v-for="chapter in rows" :key="chapter.id" class="qb-chapter-group">
      <div class="qb-chapter-row" :class="{ 'is-active': checked(chapter), 'is-zero': countsReady && !chapterCount(chapter) }">
        <AppIconButton size="compact" class="qb-chapter-toggle" :label="`${expanded.has(chapter.id) ? '收起' : '展开'}${chapter.label}`" :aria-expanded="expanded.has(chapter.id)" @click="toggleOpen(chapter.id)">
          <ChevronRight :size="14" aria-hidden="true" />
        </AppIconButton>
        <TCheckbox :aria-label="`同时看${chapter.label}`" :checked="checked(chapter)" :indeterminate="partial(chapter)" @change="emit('toggle', chapter.id)" />
        <button type="button" class="qb-chapter-name" :aria-pressed="checked(chapter)" @click="emit('exclusive', chapter.id)">{{ chapter.label }}</button>
        <small>{{ countsReady ? `${chapterCount(chapter)} 题` : '—' }}</small>
        <div v-if="chapter.mastery" class="qb-chapter-stat" :data-knowledge="chapter.id" :title="chapter.mastery.title">
          <b class="qb-chapter-rate" :class="`rate-${chapter.mastery.band}`">{{ chapter.mastery.rate }}</b>
          <OverviewTierBar :distribution="chapter.mastery.distribution" />
          <span class="qb-chapter-need" :class="{ 'is-none': chapter.mastery.need === 0 }">需关注 {{ chapter.mastery.need }} 人</span>
        </div>
      </div>
      <Transition name="fx-disclosure">
        <div v-if="expanded.has(chapter.id)" class="qb-chapter-sections">
          <div v-for="section in chapter.sections" :key="section.id" class="qb-chapter-row is-section" :class="{ 'is-active': sections.has(section.id), 'is-zero': countsReady && !(counts.get(section.id) ?? 0) }">
            <TCheckbox :aria-label="`同时看${chapter.label} · ${section.label}`" :checked="sections.has(section.id)" @change="emit('toggle', section.id)" />
            <button type="button" class="qb-chapter-name" :aria-pressed="sections.has(section.id)" @click="emit('exclusive', section.id)">{{ section.label }}</button>
            <small>{{ countsReady ? `${counts.get(section.id) ?? 0} 题` : '—' }}</small>
            <div v-if="section.mastery" class="qb-chapter-stat" :data-knowledge="section.id" :title="section.mastery.title">
              <b class="qb-chapter-rate" :class="`rate-${section.mastery.band}`">{{ section.mastery.rate }}</b>
              <OverviewTierBar :distribution="section.mastery.distribution" />
              <span class="qb-chapter-need" :class="{ 'is-none': section.mastery.need === 0 }">需关注 {{ section.mastery.need }} 人</span>
            </div>
          </div>
        </div>
      </Transition>
    </div>
  </nav>
  <p v-if="other && !error" class="qb-chapter-foot">另有 {{ other }} 题的主考小节不在本册</p>
</template>
