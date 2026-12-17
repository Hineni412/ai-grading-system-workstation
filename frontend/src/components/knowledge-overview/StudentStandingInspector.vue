<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { formatClassName } from '../../utils/class-label'
import StudentMechanisms from './StudentMechanisms.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import type { TrainingOverviewNode, TrainingOverviewStanding, TrainingOverviewStudent } from '../../api/training'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import OverviewTierBar from './OverviewTierBar.vue'
import { FOCUS_LABELS, STANDING_TIER_META, TIER_LABELS, formatPercent, masteryDetail, responseSummary, shortNodeName, type MasteryTier, type StandingTarget, type StudentStandingTargets } from './model'
import { pointTitle, standingDetailChart, type StandingChartPoint } from './standing-chart'

const props = defineProps<{
  student: TrainingOverviewStudent
  standing: TrainingOverviewStanding | null
  targets: StudentStandingTargets
  targetLabel: string
  points: StandingChartPoint[]
  index: number
  total: number
  stuckCount: number | null
}>()
const emit = defineEmits<{
  close: []
  move: [direction: -1 | 1]
  target: [node: TrainingOverviewNode]
  stuck: []
}>()

type TargetFilter = 'concern' | 'stable' | 'insufficient' | 'all'
const tiers: MasteryTier[] = ['weak', 'unsteady', 'stable', 'insufficient']
const expanded = ref(false)
const filter = ref<TargetFilter>('all')
const sessionId = ref<number | null>(null)
const mechanismSessions = computed(() => props.student.exam_positions.map(point => point.session_id))
const body = useTemplateRef<HTMLElement>('body')
const targetSection = useTemplateRef<HTMLElement>('targetSection')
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
  if (!expanded.value) {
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

// 短暂停留只预览读数，离开后恢复教师点击选择的场次。
const hoveredSession = ref<number>()
const focusedSession = ref<number>()
const selectedPoint = computed(() => props.points.find(point => point.sessionId === sessionId.value) ?? props.points.at(-1))
const currentPoint = computed(() => {
  const preview = hoveredSession.value ?? focusedSession.value
  return preview == null ? selectedPoint.value
    : props.points.find(point => point.sessionId === preview) ?? selectedPoint.value
})
function inspectGraph(event: MouseEvent) {
  const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const col = Math.floor((event.clientX - bounds.left) / bounds.width * props.points.length)
  hoveredSession.value = props.points[col]?.sessionId
}
// 省去同一组场次共有的课程前缀，保留完整悬停标题和读屏名称。
const coursePrefix = computed(() => {
  if (props.points.length < 2) return ''
  const prefix = props.points[0]?.name.match(/^.+?·\s*/)?.[0]
  return prefix && props.points.every(p => p.name.startsWith(prefix) && p.name.length > prefix.length) ? prefix : ''
})
const currentPosition = computed(() => currentPoint.value?.position)
const taken = computed(() => props.points.filter(point => point.position?.status === 'taken').length)
const absent = computed(() => props.points.filter(point => point.position?.status === 'absent').length)
const missing = computed(() => props.points.length - taken.value - absent.value)

function examScore(point: StandingChartPoint) {
  const position = point.position
  if (position?.status === 'taken') return position.score ?? '—'
  return position?.status === 'absent' ? '缺考' : '无成绩'
}

async function toggleTargets() {
  expanded.value = !expanded.value
  filter.value = 'all'
  await nextTick()
  targetSection.value?.scrollIntoView({ block: 'start' })
}

watch(() => props.student.student_id, () => {
  expanded.value = false
  filter.value = 'all'
  sessionId.value = null
  hoveredSession.value = focusedSession.value = undefined
  if (body.value) body.value.scrollTop = 0
})
</script>

<template>
  <aside id="standing-student-inspector" class="standing-inspector standing-student" aria-labelledby="standing-inspector-student" @keydown.esc.stop="emit('close')">
    <header class="standing-inspector-head">
      <div class="standing-student-heading">
        <h3 id="standing-inspector-student">{{ student.student_name }}</h3>
        <div class="standing-inspector-meta">
          <span v-if="classLabel">{{ classLabel }}</span>
          <span v-if="student.student_code">{{ student.student_code }}</span>
        </div>
        <span class="standing-tier" :class="standing?.tier ? `is-${standing.tier}` : 'is-none'">{{ tierLabel }}</span>
      </div>
      <div class="standing-student-actions">
        <AppButton size="small" :disabled="index === 0" @click="emit('move', -1)">
          <template #leading><ChevronLeft :size="15" /></template>上一名
        </AppButton>
        <span>{{ index + 1 }} / {{ total }}</span>
        <AppButton size="small" :disabled="index + 1 >= total" @click="emit('move', 1)">
          <template #leading><ChevronRight :size="15" /></template>下一名
        </AppButton>
        <AppIconButton size="small" icon="close" label="返回名单总览" @click="emit('close')" />
      </div>
    </header>

    <div ref="body" class="standing-inspector-body">
      <StudentMechanisms :student="student" :session-ids="mechanismSessions" inspector>
        <template #step-actions>
          <RouterLink class="app-text-action" :to="{ name: 'knowledge-overview', query: { view: 'steps', student: student.student_id } }">步骤记录</RouterLink>
          <AppButton variant="ghost" size="small" title="看本学期卡点溯源" @click="emit('stuck')">
            {{ stuckCount == null ? '看卡点溯源' : `反复卡点 ${stuckCount} 项` }}
          </AppButton>
        </template>
      </StudentMechanisms>
      <div class="standing-inspector-breakdown">
        <section class="standing-inspector-exams" aria-label="历次考试成绩与名次">
          <div class="standing-inspector-section-head">
            <h4>历次考试 <small>同场位次百分位</small></h4>
            <div v-if="currentPoint" class="standing-attendance">
              <span>实考 <strong>{{ taken }} / {{ points.length }} 场</strong></span>
              <span v-if="absent" class="is-weak">缺考 {{ absent }} 场</span><span v-if="missing">无成绩 {{ missing }} 场</span>
            </div>
          </div>
          <template v-if="currentPoint">
            <div class="standing-plot-scroll">
              <div class="standing-plot-track" :style="{ '--standing-exam-count': points.length }">
                <div v-if="taken" class="standing-plot-axis" aria-hidden="true"><span>100%</span><span>50%</span><span>0%</span></div>
                <div v-if="taken" class="standing-plot-graph"
                  @mousemove="inspectGraph" @mouseleave="hoveredSession = undefined"
                  v-html="standingDetailChart(points, currentPoint.sessionId)"></div>
                <div class="standing-exam-labels" aria-hidden="true">
                  <span>场次</span><span>得分</span><span>同场名次</span><span>百分位</span>
                </div>
                <div class="standing-plot-sessions" role="group" aria-label="选择考试场次">
                  <button v-for="point in points" :key="point.sessionId" type="button" class="standing-exam-point"
                    :title="point.fullName" :aria-label="pointTitle(point)"
                    :class="{ 'reading-session': currentPoint.sessionId === point.sessionId }"
                    @mouseenter="hoveredSession = point.sessionId" @mouseleave="hoveredSession = undefined"
                    @focus="hoveredSession = undefined; focusedSession = point.sessionId" @blur="focusedSession = undefined"
                    :aria-pressed="selectedPoint?.sessionId === point.sessionId" @click="sessionId = point.sessionId">
                    <span class="standing-exam-name">{{ point.name.slice(coursePrefix.length) }}</span>
                    <strong :class="{ 'is-weak': point.position?.status === 'absent' }">{{ examScore(point) }}</strong>
                    <span>{{ point.position?.status === 'taken' && point.position.rank != null ? `第${point.position.rank}名` : '—' }}</span>
                    <span>{{ point.position?.status === 'taken' ? formatPercent(point.position.percentile) : '—' }}</span>
                  </button>
                </div>
              </div>
            </div>
            <div class="standing-exam-readout" aria-live="polite">
              <strong>{{ currentPoint.fullName }}</strong>
              <template v-if="currentPosition?.status === 'taken'">
                <span v-if="currentPosition.score != null">得分 {{ currentPosition.score }}<template v-if="currentPosition.full_score != null"> / {{ currentPosition.full_score }}</template></span>
                <span v-if="currentPosition.rank != null">同场第 {{ currentPosition.rank }}<template v-if="currentPosition.participant_count != null"> / {{ currentPosition.participant_count }}</template> 名</span>
              </template>
              <span v-else :class="{ 'is-weak': currentPosition?.status === 'absent' }">{{ examScore(currentPoint) }}</span>
            </div>
          </template>
          <StatePanel v-else compact kind="empty" title="当前范围没有考试场次" />
        </section>

        <section ref="targetSection" class="standing-inspector-targets" :aria-label="`本册${targetLabel}`">
          <div class="standing-target-heading">
            <div class="standing-inspector-section-head">
              <h4>{{ expanded ? '本册' : '薄弱' }}{{ targetLabel }} <small v-if="targets.items.length">有作答 {{ targets.items.length }} 项</small></h4>
              <AppButton v-if="targets.items.length" variant="ghost" size="small" :aria-expanded="expanded" @click="toggleTargets">
                {{ expanded ? '收起' : '全部' }}{{ targetLabel }}
              </AppButton>
            </div>
            <OverviewTierBar v-if="targets.items.length" class="standing-inspector-meter" :distribution="counts" unit="项" />
            <div v-if="expanded" class="app-segmented standing-inspector-filters" role="group" :aria-label="`${targetLabel}档位`">
              <button v-for="option in filters" :key="option.key" type="button" :aria-pressed="filter === option.key" @click="filter = option.key">{{ option.label }} {{ option.count }}</button>
            </div>
          </div>
          <StatePanel v-if="!targets.items.length" compact kind="empty" :title="`本册暂无${targetLabel}作答`" />
          <template v-else>
            <template v-if="!expanded">
              <div class="standing-inspector-legend">
                <span v-for="tier in tiers.filter(key => counts[key])" :key="tier" :class="`is-${tier}`">
                  {{ TIER_LABELS[tier] }} <strong>{{ counts[tier] }}</strong>
                </span>
              </div>
              <small v-if="!preview.length" class="standing-inspector-empty">
                {{ counts.stable ? '有作答的' + targetLabel + '中未检出需关注项。' : '当前作答证据不足。' }}
              </small>
            </template>
            <div v-for="group in groups" :key="group.key" class="standing-target-group">
              <h4 v-if="group.title">{{ group.title }} <small>{{ group.items.length }} 项</small></h4>
              <ul class="standing-target-list">
                <li v-for="item in group.items" :key="item.node.knowledge_key">
                  <button type="button" class="standing-target-button" :title="masteryDetail(item.evidence)" @click="emit('target', item.node)">
                    <span class="standing-target-identity">
                      <span>{{ shortNodeName(item.node) }}</span>
                      <small v-if="!expanded || item.evidence.observation_count != null || item.evidence.focus_priority">
                        <template v-if="!expanded">{{ item.chapter }}</template>
                        <template v-if="!expanded && item.evidence.observation_count != null"> · </template>
                        <template v-if="item.evidence.response_counts">{{ responseSummary(item.evidence.response_counts, item.evidence.recent_trend) }}</template>
                        <template v-else-if="item.evidence.observation_count != null">作答 {{ item.evidence.observation_count }} 处</template>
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
            <StatePanel v-if="expanded && !groups.length" compact kind="empty" :title="`当前档位没有${targetLabel}`">
              <template #actions><AppButton size="small" variant="secondary" @click="filter = 'all'">查看全部{{ targetLabel }}</AppButton></template>
            </StatePanel>
          </template>
        </section>
      </div>
    </div>
  </aside>
</template>
