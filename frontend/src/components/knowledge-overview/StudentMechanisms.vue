<script setup lang="ts">
import { computed, defineAsyncComponent, ref, shallowRef, watch } from 'vue'
import type { MechanismProfile, RelatedLoss } from '../../api/cause-overview'
import { vSelectInput } from '../../lib/utils'
import AppButton from '../design-system/AppButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import StatePanel from '../design-system/StatePanel.vue'
import LearningRadar from './LearningRadar.vue'
import StudentPractice from './StudentPractice.vue'
import type { CauseDetailTarget } from '../results-center/CauseDetailDrawer.vue'
import { useStudentPortraits } from './student-portraits'

const CauseDetailDrawer = defineAsyncComponent(() => import('../results-center/CauseDetailDrawer.vue'))

const props = defineProps<{
  student: { student_id: string; student_name: string; class_id?: string | null }
  sessionIds: number[]
  inspector?: boolean
}>()
const portraits = useStudentPortraits()
const expanded = ref(false)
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
const comparative = computed(() => props.inspector && !!dimension.value?.comparison)
const levels = { strong: '较好', weak: '薄弱', limited: '待观察', mixed: '不明显' }
const timelines = computed(() => (semester.value?.timelines ?? []).map(t => ({
  mechanism: t.mechanism,
  events: session.value ? t.events.filter(e => e.session_id === session.value) : t.events,
})).filter(t => t.events.length))
const focused = computed(() => timelines.value.filter(t => dimension.value?.mechanisms.includes(t.mechanism)))
const states = computed(() => timelines.value.filter(t =>
  !profile.value?.dimensions.some(d => d.mechanisms.includes(t.mechanism))))
const related = computed(() => profile.value?.related_losses.filter(r =>
  dimension.value && r.dimensions.includes(dimension.value.dimension)) ?? [])
function errorCount(line: Timeline) {
  return line.events.reduce((n, e) => n + e.details.length, 0)
}
const preview = computed(() => {
  const line = focused.value.slice().sort((a, b) => errorCount(b) - errorCount(a))[0]
  if (line) return { title: line.mechanism, count: errorCount(line) + ' 次', events: line.events }
  const loss = related.value[0]
  if (!loss || selected.value === 5) return null
  const events = related.value.filter(r => r.kind === loss.kind)
  return { title: lossLabel(loss), count: events.length + ' 题', events }
})
const scope = computed(() => [props.student.student_id, ...props.sessionIds].join(':'))
watch(scope, () => { session.value = 0 })
watch(profile, view => {
  selected.value = view?.focus_index ?? 0
  expanded.value = false
  active.value = null
  target.value = null
})
watch([scope, retry, portraits.revision], async (_, __, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  failed.value = false
  semester.value = null
  if (!props.sessionIds.length) return
  try {
    const data = await portraits.read(Number(props.student.student_id), props.sessionIds, props.inspector)
    if (current) semester.value = data
  } catch {
    if (current) failed.value = true
  }
}, { immediate: true })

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
  <section class="student-mechanisms" :class="{ 'in-inspector': inspector }" aria-label="学习肖像">
    <div class="portrait-header">
      <h4 v-if="inspector">学习肖像</h4>
      <div v-if="profile?.session_count && !comparative" class="portrait-legend">
        <span>个人</span><span>本班</span>达成率 · {{ profile.scale_start }}%–100%
      </div>
      <AppSelect v-if="semester" v-select-input class="portrait-scope" aria-label="肖像考试范围" :options="options"
        :value="session" @change="session = Number($event)" />
    </div>
    <StatePanel v-if="failed" compact kind="error" title="暂时无法读取学习肖像" retry-label="重新读取肖像" @retry="retry++" />
    <StatePanel v-else-if="!sessionIds.length || profile?.session_count === 0" compact kind="empty" title="所选考试暂无有效成绩" />
    <StatePanel v-else-if="!profile" class="portrait-loading" compact kind="loading" title="正在读取学习肖像" />
    <template v-else-if="dimension">
      <StudentPractice v-if="inspector && profile.practice" :key="session" :items="profile.practice" :single="!!session"
        @paper="showPaper" />
      <div v-if="comparative" class="comparison-summary">
        <h4>六维表现</h4>
        <span class="portrait-legend"><span>个人</span><span>同水平</span></span>
        <span>{{ profile.summary }}</span>
      </div>
      <p v-if="!inspector">{{ profile.summary }}</p>
      <div class="portrait-comparison">
        <LearningRadar :dimensions="profile.dimensions" :start="profile.scale_start" :selected="selected" @select="selected = $event" />
        <div v-if="comparative" class="dimensions calibrated">
          <div class="column-labels"><span>考查维度</span><span>对照项</span><span>差值</span><span>表现</span></div>
          <button v-for="(d, i) in profile.dimensions" :key="d.dimension" type="button"
            :aria-pressed="selected === i" @click="selected = i">
            <b>{{ d.dimension }}</b><span>{{ d.comparison!.count }}</span>
            <span>{{ d.comparison!.gap == null ? '—' : (d.comparison!.gap > 0 ? '+' : '') + d.comparison!.gap }}</span>
            <strong :class="{ below: d.comparison!.status === 'weak', above: d.comparison!.status === 'strong',
              muted: ['limited','mixed'].includes(d.comparison!.status) }">{{ levels[d.comparison!.status] }}</strong>
          </button>
          <small class="difference-note">差值为个人与同水平同学的达成率之差，单位为百分点</small>
        </div>
        <div v-else class="dimensions">
          <div class="column-labels"><span>考查维度</span><span>个人</span><span>本班</span><span>差值</span></div>
          <button v-for="(d, i) in profile.dimensions" :key="d.dimension" type="button"
            :aria-pressed="selected === i" @click="selected = i">
            <b>{{ d.dimension }}</b>
            <span :class="{ muted: !d.sufficient }">{{ d.sufficient ? d.score + '%' : '暂未充分考查' }}</span>
            <small>{{ d.class_sufficient ? d.class_score + '%' : '暂未充分考查' }}</small>
            <strong :class="{ below: (d.delta ?? 0) < 0, above: (d.delta ?? 0) > 0 }">
              {{ d.delta == null ? '—' : (d.delta > 0 ? '+' : '') + d.delta }}
            </strong>
          </button>
          <small class="difference-note">差值单位为百分点</small>
        </div>
      </div>
      <div v-if="inspector" class="portrait-focus">
        <div class="portrait-readout">
          <strong v-if="dimension.comparison" aria-live="polite">
            {{ dimension.dimension }} · {{ dimension.comparison.exams }} 场 {{ dimension.comparison.count }} 项
            <template v-if="dimension.comparison.gap != null">
              · 个人 {{ dimension.comparison.own }}% ｜ 同水平 {{ dimension.comparison.expected }}%
            </template>
            <template v-else> · 可对照项不足 3 个</template>
          </strong>
          <strong v-else aria-live="polite">
            {{ dimension.dimension }} · {{ dimension.sufficient ? dimension.score + '%' : '暂未充分考查' }}
            <template v-if="dimension.delta != null">
              {{ dimension.delta === 0 ? '与本班持平' : `比本班${dimension.delta > 0 ? '高' : '低'} ${Math.abs(dimension.delta)} 个百分点` }}
            </template>
          </strong>
          <AppButton size="small" variant="ghost" :aria-expanded="expanded" @click="expanded = !expanded">
            {{ expanded ? '收起失分记录' : '看失分记录' }}
          </AppButton>
        </div>
        <div v-if="preview" class="portrait-examples">
          <span>{{ preview.title }} {{ preview.count }}</span>
          <button v-for="e in preview.events.slice(-2)" :key="e.session_id + ':' + e.question_id" class="app-text-action"
            type="button" :title="`查看原卷 · ${e.session_name} · ${e.question_id}`" @click="showPaper(preview.title, preview.events, e, $event)">
            <span>{{ e.session_name.replace(/学情反馈$/, '') || e.session_name }}</span> · {{ e.question_id }}
          </button>
        </div>
        <small v-else-if="comparative">该维度暂无可定位的失分记录。</small>
        <small v-else-if="!dimension.sufficient">该维度考查不足 3 个评分项，暂不比较达成率。</small>
        <small v-else>考查 {{ dimension.opportunity_count }} 个评分项，未发现明确的过程失误。</small>
        <small v-if="profile.honest_states.unlabeled_sessions.length" class="portrait-note">
          有 {{ profile.honest_states.unlabeled_sessions.length }} 场未补标，已作答解答题未计入六维。
        </small>
        <details v-if="comparative" class="criteria">
          <summary>如何判断强弱 · 查看全班对比</summary>
          <p>同场同班总分率相差不超过 12 个百分点的其他同学，至少 5 人有同题同维度记录才对照。空白不参与，多维共用题按维度数分摊权重，过程与规范单独计算。虚线为同水平表现，向外表示较好。</p>
          <p>可对照项满 8 个，至少 2 场各有 2 项以上，差值达到 6 个百分点且至少三分之二的这些场次方向一致，才提示相对较好或薄弱。单场只看差值。</p>
          <p>原口径含选填和未作答，共 {{ dimension.opportunity_count }} 项 ·
            个人 {{ dimension.sufficient ? dimension.score + '%' : '证据不足' }} ｜ 本班 {{ dimension.class_sufficient ? dimension.class_score + '%' : '证据不足' }}</p>
        </details>
      </div>
      <template v-if="!inspector || expanded">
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
          <template v-if="!inspector">
            <h4>{{ dimension.dimension }}</h4>
            <span>个人 {{ dimension.sufficient ? dimension.score + '%' : '暂未充分考查' }} /
              本班 {{ dimension.class_sufficient ? dimension.class_score + '%' : '暂未充分考查' }}</span>
          </template>
          <strong>解答过程失误机制</strong>
          <small>考查 {{ dimension.opportunity_count }} 个评分项，失误 {{ dimension.error_count }} 次，占明确失分 {{ dimension.error_share }}%</small>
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
              <strong>{{ line.mechanism }} · {{ errorCount(line) }} 次</strong>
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
.student-mechanisms {
  --baseline: #8295b1;
  display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--space-3);
  container-type: inline-size; font-variant-numeric: tabular-nums;
}
.portrait-header, .portrait-legend, .portrait-readout, .portrait-examples {
  display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-1) var(--space-3);
}
.portrait-header h4 { font-size: var(--font-size-body); font-weight: var(--font-weight-semibold); }
.portrait-legend { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.comparison-summary { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); align-items: center; font-size: var(--font-size-dense); }
.comparison-summary > span:last-child { flex: 1 1 16rem; text-align: right; }
.criteria { margin-top: var(--space-1); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.criteria summary { padding-block: var(--space-1); }
.criteria p { margin-block: var(--space-1); }
.portrait-legend span::before {
  content: ''; display: inline-block; width: 20px; margin-right: var(--space-1);
  vertical-align: middle; border-top: 2px solid var(--color-accent);
}
.portrait-legend span:last-child::before { border-top: 2px dashed var(--baseline); }
.portrait-header .portrait-scope { width: min(100%, 202px); margin-left: auto; }
.in-inspector .portrait-loading { min-height: clamp(310px, 32cqi + 100px, 360px); }
.portrait-comparison { display: grid; align-items: center; gap: var(--space-3); }
@container (min-width: 585px) {
  .portrait-comparison { grid-template-columns: minmax(0, 1fr) minmax(290px, 1fr); }
}
.difference-note { display: block; margin-top: var(--space-1); text-align: right; padding-inline: var(--space-2); }
.portrait-focus {
  background: var(--color-bg-app); border-inline-start: 3px solid var(--color-accent); overflow-wrap: anywhere;
  padding: var(--space-1) var(--space-3) var(--space-2); font-size: var(--font-size-dense);
}
.portrait-readout { justify-content: space-between; color: var(--color-accent-active); }
.portrait-examples button {
  display: inline-flex; align-items: center; gap: var(--space-1); min-height: var(--control-height-small);
  border: 0; font-size: var(--font-size-caption); padding: 0 var(--space-1);
}
.portrait-examples button span { max-width: 10em; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.portrait-note { display: block; margin-top: var(--space-1); }
h4, p { margin: 0; }
small, .muted, .reference { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
details { border-top: 1px solid var(--color-border-default); }
summary { cursor: pointer; padding-block: var(--space-3); font-weight: var(--font-weight-semibold); }
.timeline button, .dimensions button { display: grid; text-align: left; gap: var(--space-1); width: 100%; cursor: pointer; padding: var(--space-2); border: none; background: transparent; color: inherit; font: inherit; border-radius: var(--radius-control); }
.timeline button:hover, .dimensions button:hover { background: var(--color-bg-app); }
.in-inspector .dimensions { font-size: var(--font-size-dense); }
.dimensions button, .column-labels { display: grid; grid-template-columns: 5.3rem 1fr 1fr 3.9rem; align-items: center; text-align: right; min-height: 32px; padding: var(--space-1) var(--space-2); gap: var(--space-1); }
.column-labels { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.calibrated button, .calibrated .column-labels { grid-template-columns: minmax(5.3rem, 1.5fr) 1fr 1fr 1fr; }
.column-labels span:first-child { text-align: left; }
.below { color: var(--color-danger); }
.above { color: var(--color-success); }
.related, .focus-summary strong { border-top: 1px solid var(--color-border-default); padding-top: var(--space-2); }
.dimensions b { text-align: left; font-weight: var(--font-weight-semibold); }
.dimensions button[aria-pressed="true"] { color: var(--color-accent-active); background: var(--color-bg-selected); }
.reference { display: flex; gap: var(--space-1) var(--space-3); flex-wrap: wrap; padding: var(--space-2); background: var(--color-bg-subtle); border-radius: 6px; }
.focus-summary, .timeline { display: grid; gap: var(--space-1); overflow-wrap: anywhere; }
.in-inspector .focus-summary { display: flex; align-items: baseline; flex-wrap: wrap; column-gap: var(--space-3); }
.in-inspector .focus-summary strong { border: none; padding-top: 0; }
.timeline + .timeline { margin-top: var(--space-3); }
.timeline button span:first-child { color: var(--color-accent); }
.timeline button b { color: var(--color-warning); }
</style>
