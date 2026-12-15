<script setup lang="ts">
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { formatClassName } from '../../utils/class-label'
import { vContentChange } from '../../lib/utils'
import StudentMechanisms from './StudentMechanisms.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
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

const currentPoint = computed(() => props.points.find(point => point.sessionId === sessionId.value) ?? props.points.at(-1))
const currentPosition = computed(() => currentPoint.value?.position)
const taken = computed(() => props.points.filter(point => point.position?.status === 'taken').length)
const absent = computed(() => props.points.filter(point => point.position?.status === 'absent').length)
const missing = computed(() => props.points.length - taken.value - absent.value)

function examLabel(point: StandingChartPoint) {
  if (point.position?.status === 'taken') return point.position.percentile == null ? '已参考' : formatPercent(point.position.percentile)
  return point.position?.status === 'absent' ? '缺考' : '无成绩'
}

async function toggleTargets() {
  expanded.value = !expanded.value
  filter.value = 'all'
  await nextTick()
  if (expanded.value) targetSection.value?.scrollIntoView({ block: 'start' })
  else if (body.value) body.value.scrollTop = 0
}

watch(() => props.student.student_id, () => {
  expanded.value = false
  filter.value = 'all'
  sessionId.value = null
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
        <AppButton variant="ghost" size="small" title="看卡点溯源" @click="emit('stuck')">
          {{ stuckCount == null ? '看卡点溯源' : `反复卡点 ${stuckCount} 项` }}
        </AppButton>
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

    <div ref="body" v-content-change="student.student_id" class="standing-inspector-body">
      <StudentMechanisms :key="student.student_id" :student="student" :session-ids="mechanismSessions" inspector />
      <div class="standing-inspector-breakdown">
        <section class="standing-inspector-exams" aria-label="各场位置">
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

        <section ref="targetSection" class="standing-inspector-targets" :aria-label="`本册${targetLabel}`">
          <div class="standing-target-heading">
            <div class="standing-inspector-section-head">
              <h4>本册{{ targetLabel }} <small v-if="targets.items.length">有作答 {{ targets.items.length }} 项</small></h4>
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
            <StatePanel v-if="expanded && !groups.length" compact kind="empty" :title="`当前档位没有${targetLabel}`">
              <template #actions><AppButton size="small" variant="secondary" @click="filter = 'all'">查看全部{{ targetLabel }}</AppButton></template>
            </StatePanel>
          </template>
        </section>
      </div>
    </div>
  </aside>
</template>
