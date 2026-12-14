<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { formatClassName } from '../../utils/class-label'
import { vContentChange } from '../../lib/utils'
import StudentMechanisms from './StudentMechanisms.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { computed, ref, useTemplateRef, watch } from 'vue'
import type { TrainingOverviewNode, TrainingOverviewStanding, TrainingOverviewStudent } from '../../api/training'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import OverviewTierBar from './OverviewTierBar.vue'
import { FOCUS_LABELS, STANDING_TIER_META, TIER_LABELS, formatPercent, masteryDetail, shortNodeName, type MasteryTier, type StandingTarget, type StudentStandingTargets } from './model'
import { standingDetailChart, type StandingChartPoint } from './standing-chart'

const props = defineProps<{
  student: TrainingOverviewStudent
  standing: TrainingOverviewStanding | null
  targets: StudentStandingTargets
  targetLabel: string
  points: StandingChartPoint[]
  index: number
  total: number
}>()
const emit = defineEmits<{
  close: []
  move: [direction: -1 | 1]
  target: [node: TrainingOverviewNode]
  stuck: []
}>()

type Panel = 'overview' | 'targets' | 'exams' | 'mechanisms'
type TargetFilter = 'concern' | 'stable' | 'insufficient' | 'all'
const tiers: MasteryTier[] = ['weak', 'unsteady', 'stable', 'insufficient']
const panel = ref<Panel>('overview')
const filter = ref<TargetFilter>('concern')
const sessionId = ref<number | null>(null)
const mechanismSessions = computed(() => props.student.exam_positions.map(point => point.session_id))
const body = useTemplateRef<HTMLElement>('body')
const panels = computed<{ key: Panel; label: string }[]>(() => [
  { key: 'overview', label: '概览' }, { key: 'targets', label: `全部${props.targetLabel}` }, { key: 'exams', label: '各场位置' }, { key: 'mechanisms', label: '学习肖像' },
])
const classLabel = computed(() => formatClassName(props.student.class_id))
const tierLabel = computed(() => props.standing?.tier ? STANDING_TIER_META[props.standing.tier].label : '场次不足')
const counts = computed(() => props.targets.distribution)
const concernCount = computed(() => counts.value.weak + counts.value.unsteady)
const filters = computed<{ key: TargetFilter; label: string; count: number }[]>(() => [
  { key: 'concern', label: '需关注', count: concernCount.value },
  { key: 'stable', label: '较稳定', count: counts.value.stable },
  { key: 'insufficient', label: '证据不足', count: counts.value.insufficient },
  { key: 'all', label: '全部', count: props.targets.items.length },
])

const isConcern = (item: StandingTarget) => item.tier === 'weak' || item.tier === 'unsteady'
const focusOrder = { priority: 0, stretch: 2 }
const focusRank = (item: StandingTarget) => item.evidence.focus_priority ? focusOrder[item.evidence.focus_priority] : 1
const compareTargets = (a: StandingTarget, b: StandingTarget) =>
  (isConcern(a) && isConcern(b) ? focusRank(a) - focusRank(b) : 0)
  || tiers.indexOf(a.tier) - tiers.indexOf(b.tier) || a.evidence.mastery - b.evidence.mastery
const preview = computed(() => props.targets.items.filter(isConcern).sort(compareTargets).slice(0, 3))
const groups = computed(() => {
  if (panel.value === 'overview') {
    return preview.value.length ? [{ key: 'preview', title: '', items: preview.value }] : []
  }
  const chapters = new Map<string, { key: string; title: string; items: StandingTarget[] }>()
  for (const item of props.targets.items) {
    if (filter.value === 'concern' ? !isConcern(item) : filter.value !== 'all' && item.tier !== filter.value) continue
    const key = item.node.chapter_key
    let group = chapters.get(key)
    if (!group) { group = { key, title: item.chapter, items: [] }; chapters.set(key, group) }
    group.items.push(item)
  }
  for (const group of chapters.values()) group.items.sort(compareTargets)
  return [...chapters.values()]
})

const currentPoint = computed(() => props.points.find(point => point.sessionId === sessionId.value) ?? props.points.at(-1))
const currentPosition = computed(() => currentPoint.value?.position)
const taken = computed(() => props.points.filter(point => point.position?.status === 'taken').length)
const absent = computed(() => props.points.filter(point => point.position?.status === 'absent').length)
const missing = computed(() => props.points.length - taken.value - absent.value)

function examLabel(point: StandingChartPoint) {
  if (point.position?.status === 'taken') return point.position.percentile == null ? '已参考' : formatPercent(point.position.percentile)
  return point.position?.status === 'absent' ? '缺考' : '无成绩'
}

watch(() => props.student.student_id, () => {
  filter.value = concernCount.value ? 'concern' : 'all'
  sessionId.value = null
}, { immediate: true })
watch([panel, filter, () => props.student.student_id], () => {
  if (body.value) body.value.scrollTop = 0
}, { flush: 'post' })
</script>

<template>
  <aside id="standing-student-inspector" class="standing-inspector" aria-labelledby="standing-inspector-student" @keydown.esc.stop="emit('close')">
    <header class="standing-inspector-head">
      <div>
        <h3 id="standing-inspector-student">{{ student.student_name }}</h3>
        <p class="standing-inspector-meta">
          <span v-if="student.student_code">{{ student.student_code }}</span>
          <span v-if="classLabel">{{ classLabel }}</span><span>{{ tierLabel }}</span>
        </p>
      </div>
      <AppIconButton size="small" icon="close" label="返回名单总览" @click="emit('close')" />
    </header>
    <div class="standing-inspector-tabs">
      <div class="app-segmented" role="group" aria-label="学生档案内容">
        <button v-for="option in panels" :key="option.key" type="button" :aria-pressed="panel === option.key" @click="panel = option.key">{{ option.label }}</button>
      </div>
    </div>

    <div ref="body" v-content-change="student.student_id + ':' + panel + ':' + filter" class="standing-inspector-body">
      <StudentMechanisms v-if="panel === 'overview' || panel === 'mechanisms'" :key="student.student_id"
        :student="student" :session-ids="mechanismSessions" :compact="panel === 'overview'" @expand="panel = 'mechanisms'" />
      <section v-if="panel === 'overview' || panel === 'targets'" :aria-label="`本册${targetLabel}`">
        <div v-if="panel === 'overview'" class="standing-inspector-section-head">
          <h4>本册{{ targetLabel }}</h4>
          <small v-if="targets.items.length">有作答 {{ targets.items.length }} 项</small>
        </div>
        <StatePanel v-if="!targets.items.length" compact kind="empty" :title="`本册暂无${targetLabel}作答`" />
        <template v-else>
          <template v-if="panel === 'overview'">
            <OverviewTierBar class="standing-inspector-meter" :distribution="counts" unit="项" />
            <div class="standing-inspector-legend">
              <span v-for="tier in tiers.filter(key => counts[key])" :key="tier" :class="`is-${tier}`">
                {{ TIER_LABELS[tier] }} <strong>{{ counts[tier] }}</strong>
              </span>
            </div>
            <div class="standing-inspector-section-head">
              <small v-if="preview.length">需关注{{ targetLabel }} · 先看 {{ preview.length }} 项</small>
              <small v-else-if="counts.stable">有作答的{{ targetLabel }}中未检出需关注项。</small>
              <small v-else>当前作答证据不足。</small>
              <AppButton variant="ghost" size="small" @click="panel = 'targets'">全部{{ targetLabel }}</AppButton>
            </div>
          </template>
          <div v-else class="app-segmented standing-inspector-filters" role="group" :aria-label="`${targetLabel}档位`">
            <button v-for="option in filters" :key="option.key" type="button" :aria-pressed="filter === option.key" @click="filter = option.key">{{ option.label }} {{ option.count }}</button>
          </div>
          <div v-for="group in groups" :key="group.key" class="standing-target-group">
            <h4 v-if="group.title">{{ group.title }} <small>{{ group.items.length }} 项</small></h4>
            <ul class="standing-target-list">
              <li v-for="item in group.items" :key="item.node.knowledge_key">
                <button type="button" class="standing-target-button" :title="masteryDetail(item.evidence)" @click="emit('target', item.node)">
                  <span class="standing-target-identity">
                    <span>{{ shortNodeName(item.node) }}</span>
                    <small v-if="panel === 'overview' || item.evidence.observation_count != null || item.evidence.focus_priority">
                      <template v-if="panel === 'overview'">{{ item.chapter }}</template>
                      <template v-if="panel === 'overview' && item.evidence.observation_count != null"> · </template>
                      <template v-if="item.evidence.observation_count != null">作答 {{ item.evidence.observation_count }} 处</template>
                      <span v-if="item.evidence.focus_priority" class="standing-target-focus" :data-focus="item.evidence.focus_priority">
                        {{ FOCUS_LABELS[item.evidence.focus_priority] }}
                      </span>
                    </small>
                  </span>
                  <span class="standing-target-status" :class="`is-${item.tier}`">{{ TIER_LABELS[item.tier] }}</span>
                  <span class="standing-target-mastery" title="掌握度" :aria-label="`掌握度 ${formatPercent(item.evidence.mastery)}`">{{ formatPercent(item.evidence.mastery) }}</span>
                </button>
              </li>
            </ul>
          </div>
          <StatePanel v-if="panel === 'targets' && !groups.length" compact kind="empty" :title="`当前档位没有${targetLabel}`">
            <template #actions><AppButton size="small" variant="secondary" @click="filter = 'all'">查看全部{{ targetLabel }}</AppButton></template>
          </StatePanel>
        </template>
      </section>

      <section v-if="panel === 'overview' || panel === 'exams'" class="standing-inspector-exams" aria-label="各场位置">
        <div class="standing-inspector-section-head"><h4>各场位置</h4><small>同场位次百分位</small></div>
        <template v-if="currentPoint">
          <div class="standing-attendance">
            <span>实考 <strong>{{ taken }} / {{ points.length }} 场</strong></span>
            <span v-if="absent" class="is-weak">缺考 {{ absent }} 场</span><span v-if="missing">无成绩 {{ missing }} 场</span>
          </div>
          <div class="standing-plot-scroll">
            <div class="standing-plot-track" :style="{ '--standing-exam-count': points.length }">
              <div v-if="taken" class="standing-plot-axis" aria-hidden="true"><span>100%</span><span>50%</span><span>0%</span></div>
              <div v-if="taken" class="standing-plot-graph" v-html="standingDetailChart(points, currentPoint.sessionId)"></div>
              <div class="standing-plot-sessions" role="group" aria-label="选择考试场次">
                <button v-for="point in points" :key="point.sessionId" type="button" class="standing-exam-point"
                  :aria-pressed="currentPoint.sessionId === point.sessionId" @click="sessionId = point.sessionId">
                  <span>{{ point.name }}</span><strong :class="{ 'is-weak': point.position?.status === 'absent' }">{{ examLabel(point) }}</strong>
                </button>
              </div>
            </div>
          </div>
          <div class="standing-exam-readout" aria-live="polite">
            <strong>{{ currentPoint.name }}</strong>
            <template v-if="currentPosition?.status === 'taken'">
              <span v-if="currentPosition.score != null">得分 {{ currentPosition.score }}<template v-if="currentPosition.full_score != null"> / {{ currentPosition.full_score }}</template></span>
              <span v-if="currentPosition.rank != null">同场第 {{ currentPosition.rank }}<template v-if="currentPosition.participant_count != null"> / {{ currentPosition.participant_count }}</template> 名</span>
            </template>
            <span v-else :class="{ 'is-weak': currentPosition?.status === 'absent' }">{{ examLabel(currentPoint) }}</span>
          </div>
        </template>
        <StatePanel v-else compact kind="empty" title="当前范围没有考试场次" />
      </section>
    </div>

    <footer class="standing-inspector-foot">
      <AppButton variant="ghost" size="small" :disabled="index === 0" @click="emit('move', -1)">
        <template #leading><ChevronLeft :size="15" /></template>上一名
      </AppButton>
      <span>{{ index + 1 }} / {{ total }}</span>
      <AppButton variant="ghost" size="small" @click="emit('stuck')">看卡点链路</AppButton>
      <AppButton variant="ghost" size="small" :disabled="index + 1 >= total" @click="emit('move', 1)">
        <template #leading><ChevronRight :size="15" /></template>下一名
      </AppButton>
    </footer>
  </aside>
</template>
