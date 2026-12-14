<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import { onRemoteApiDataWritten } from '../../api/client'
import { getMechanismProfile, type MechanismProfile, type RelatedLoss } from '../../api/cause-overview'
import { vSelectInput } from '../../lib/utils'
import AppSelect from '../design-system/AppSelect.vue'
import StatePanel from '../design-system/StatePanel.vue'
import LearningRadar from './LearningRadar.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from '../results-center/CauseDetailDrawer.vue'

const props = defineProps<{
  student: { student_id: string; student_name: string; class_id?: string | null }
  sessionIds: number[]
  compact?: boolean
}>()
const emit = defineEmits<{ expand: [] }>()
type Timeline = MechanismProfile['timelines'][number]
type Evidence = Pick<Timeline['events'][number], 'question_id' | 'session_id' | 'session_name'>
const failed = ref(false)
const target = ref<CauseDetailTarget | null>(null)
const active = ref<Evidence | null>(null)
const retry = ref(0)
let origin: HTMLElement | null = null
function restoreFocus() { origin?.focus({ preventScroll: true }) }
const semester = shallowRef<MechanismProfile | null>(null)
const session = ref(0)
const selected = ref(0)
const profile = computed(() => session.value ? semester.value?.session_views[session.value] : semester.value)
const options = computed(() => [
  { label: `本学期累计（${semester.value?.sessions.length ?? props.sessionIds.length} 场）`, value: 0 },
  ...(semester.value?.sessions ?? []).map(s => ({ label: s.session_name, value: s.session_id })),
])
const dimension = computed(() => profile.value?.dimensions[selected.value])
const timelines = computed(() => (semester.value?.timelines ?? []).map(t => ({
  mechanism: t.mechanism,
  events: session.value ? t.events.filter(e => e.session_id === session.value) : t.events,
})).filter(t => t.events.length))
const focused = computed(() => timelines.value.filter(t => dimension.value?.mechanisms.includes(t.mechanism)))
const states = computed(() => timelines.value.filter(t =>
  !profile.value?.dimensions.some(d => d.mechanisms.includes(t.mechanism))))
const related = computed(() => profile.value?.related_losses.filter(r =>
  dimension.value && r.dimensions.includes(dimension.value.dimension)) ?? [])
const scope = computed(() => [props.student.student_id, ...props.sessionIds].join(':'))
watch(scope, () => { session.value = 0 })
watch(() => props.compact, compact => { if (compact) session.value = 0 })
watch(profile, view => {
  selected.value = view?.focus_index ?? 0
  active.value = null
  target.value = null
})
function invalidate() { retry.value++ }
window.addEventListener('api-data-written', invalidate)
onScopeDispose(() => window.removeEventListener('api-data-written', invalidate))
onScopeDispose(onRemoteApiDataWritten(invalidate))
watch([scope, retry], async (_, __, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  failed.value = false
  semester.value = null
  if (!props.sessionIds.length) return
  try {
    const data = await getMechanismProfile(Number(props.student.student_id), props.sessionIds, controller.signal)
    if (!controller.signal.aborted) semester.value = data
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}, { immediate: true })

function openPortrait() {
  if (failed.value) retry.value++
  emit('expand')
}

function lossLabel(loss: RelatedLoss) {
  return loss.kind === 'blank' ? '未作答' : '选填失分（不推测过程）'
}

function showPaper(title: string, events: Evidence[], event: Evidence, trigger: Event) {
  if (!semester.value) return
  origin = trigger.currentTarget as HTMLElement
  active.value = event
  const studentId = semester.value.student_id
  target.value = {
    kind: 'roster', title, reason: title, initialId: studentId,
    questionId: event.question_id,
    students: [{ student_id: studentId, student_name: props.student.student_name, class_name: props.student.class_id ?? '',
      papers: events.map(e => ({
        sessionId: e.session_id, sessionName: e.session_name, questionIds: [e.question_id],
      })),
    }],
  }
}
</script>

<template>
  <section class="student-mechanisms" aria-label="学习肖像">
    <button v-if="compact" type="button" class="portrait-preview" @click="openPortrait">
      <strong>学习肖像 ›</strong>
      {{ semester?.summary ?? (failed ? '暂时无法读取，点击重试' : sessionIds.length ? '正在读取学习肖像' : '暂无考试记录') }}
    </button>
    <template v-else>
      <AppSelect v-if="semester" v-select-input class="app-select" aria-label="肖像考试范围" :options="options"
        :value="session" @change="session = Number($event)" />
      <StatePanel v-if="failed" compact kind="error" title="暂时无法读取学习肖像" retry-label="重新加载" @retry="retry++" />
      <StatePanel v-else-if="!sessionIds.length || profile?.session_count === 0" compact kind="empty" title="所选考试暂无有效成绩" />
      <StatePanel v-else-if="!profile" compact kind="loading" title="正在读取学习肖像" />
      <template v-else-if="dimension">
        <p>{{ profile.summary }}</p>
        <LearningRadar :dimensions="profile.dimensions" :start="profile.scale_start" :selected="selected" @select="selected = $event" />
        <div class="dimensions">
          <div class="column-labels"><span>考查维度</span><span>个人</span><span>本班</span><span>差值</span></div>
          <button v-for="(d, i) in profile.dimensions" :key="d.dimension" type="button"
            :aria-pressed="selected === i" @click="selected = i">
            <b>{{ d.dimension }}</b>
            <span :class="{ muted: !d.sufficient }">{{ d.sufficient ? d.score + '%' : '暂未充分考查' }}</span>
            <small>{{ d.class_sufficient ? d.class_score + '%' : '暂未充分考查' }}</small>
            <strong :class="{ below: (d.delta ?? 0) < 0, above: (d.delta ?? 0) > 0 }">
              {{ d.delta == null ? '—' : (d.delta > 0 ? '+' : '') + d.delta + '%' }}
            </strong>
          </button>
        </div>
        <div class="reference">
          <strong>完整作答参照</strong>
          <span v-if="profile.objective_summary">选填得分率 {{ profile.objective_summary.score_rate }}% / 本班 {{ profile.objective_summary.class_score_rate }}%</span>
          <span>未作答 {{ profile.honest_states.blank_count }} 处</span>
          <span>原因未明 {{ profile.honest_states.unknown_count }} 处</span>
          <span v-if="profile.honest_states.unlabeled_sessions.length">
            未补标 {{ profile.honest_states.unlabeled_sessions.length }} 场，已作答解答题未计入
            {{ profile.honest_states.unlabeled_sessions.map(s => s.session_name).join('、') }}
          </span>
        </div>
        <div class="focus-summary" aria-live="polite">
          <h4>{{ dimension.dimension }}</h4>
          <span>个人 {{ dimension.sufficient ? dimension.score + '%' : '暂未充分考查' }} /
            本班 {{ dimension.class_sufficient ? dimension.class_score + '%' : '暂未充分考查' }}</span>
          <small>考查 {{ dimension.opportunity_count }} 个评分项</small>
          <strong>解答过程失误机制</strong>
          <small>失误 {{ dimension.error_count }} 次，占明确失分 {{ dimension.error_share }}%</small>
          <small v-if="!focused.length">未发现明确的过程失误。</small>
        </div>
        <template v-for="(lines, group) in [focused, states]" :key="group">
          <div v-if="group && selected !== 5" class="timeline related">
            <strong>选填与未作答失分题</strong>
            <small v-if="!related.length">该维度没有相关失分题。</small>
            <button v-for="r in related" :key="r.session_id + ':' + r.question_id" type="button"
              @click="showPaper(lossLabel(r), related, r, $event)">
              <span>{{ r.session_name }} · {{ r.question_id }} · 查看原卷</span>
              <small>{{ lossLabel(r) }} · {{ r.score }}/{{ r.max_score }} 分</small>
            </button>
          </div>
          <component :is="group ? 'details' : 'div'" v-if="lines.length">
            <summary v-if="group">未作答与原因未明的题目</summary>
            <div v-for="line in lines" :key="line.mechanism" class="timeline">
              <strong>{{ line.mechanism }} · {{ line.events.reduce((n, e) => n + e.details.length, 0) }} 次</strong>
              <button v-for="e in line.events" :key="e.session_id + ':' + e.question_id" type="button"
                @click="showPaper(line.mechanism, line.events, e, $event)">
                <span>{{ e.session_name }} · {{ e.question_id }} <b v-if="e.previous && !group">以前也错过</b></span>
                <span v-for="(detail, j) in e.details" :key="j">{{ detail.step_id }} {{ detail.text }}</span>
                <small>本班同题同{{ group ? '状态' : '机制' }} {{ e.class_count }} 人（含本人） · 查看原卷</small>
              </button>
            </div>
          </component>
        </template>
      </template>
    </template>
    <CauseDetailDrawer v-if="active" :session-id="active.session_id" :session-name="active.session_name"
      :themes="[]" :target="target" :class-name="student.class_id ?? ''" @close="target = null"
      @restore-focus="restoreFocus" />
  </section>
</template>

<style scoped>
.student-mechanisms { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--space-3); font-variant-numeric: tabular-nums; }
h4, p { margin: 0; }
small, .muted, .reference { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
details { border-top: 1px solid var(--color-border-default); }
summary { cursor: pointer; padding-block: var(--space-3); font-weight: var(--font-weight-semibold); }
button { display: grid; text-align: left; gap: var(--space-1); width: 100%; cursor: pointer; padding: var(--space-2); border: none; background: transparent; color: inherit; font: inherit; border-radius: 6px; }
button:hover { background: var(--color-bg-app); }
.portrait-preview { display: block; background: var(--color-bg-subtle); }
.portrait-preview strong { margin-right: var(--space-2); color: var(--color-accent); }
.dimensions button, .column-labels { display: grid; grid-template-columns: 5.3rem 1fr 1fr 3.9rem; align-items: center; text-align: right; min-height: 32px; padding: var(--space-1) var(--space-2); gap: var(--space-1); }
.column-labels { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.column-labels span:first-child { text-align: left; }
.below { color: var(--color-danger); }
.above { color: var(--color-success); }
.related, .focus-summary strong { border-top: 1px solid var(--color-border-default); padding-top: var(--space-2); }
.dimensions b { text-align: left; font-weight: var(--font-weight-semibold); }
button[aria-pressed="true"] { color: var(--color-accent-active); background: var(--color-bg-selected); }
.reference { display: flex; gap: var(--space-1) var(--space-3); flex-wrap: wrap; padding: var(--space-2); background: var(--color-bg-subtle); border-radius: 6px; }
.focus-summary, .timeline { display: grid; gap: var(--space-1); overflow-wrap: anywhere; }
.timeline + .timeline { margin-top: var(--space-3); }
.timeline button span:first-child { color: var(--color-accent); }
.timeline button b { color: var(--color-warning); }
</style>
