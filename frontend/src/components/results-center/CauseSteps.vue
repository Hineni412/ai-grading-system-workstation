<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { vContentChange } from '../../lib/utils'
import { classAnalysisApi, type ClassAnalysisResponse } from '../../api/class-analysis'
import type { KeyStepStats } from '../../api/step-diagnosis'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { formatPercent } from '../../lib/format'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import StepTraceGraph from '../knowledge-overview/StepTraceGraph.vue'
import { seventhBadge, toneLabel } from '../knowledge-overview/step-trace'
import { cachedClassAnalysis, rememberClassAnalysis } from './class-analysis-cache'

const props = defineProps<{ sessionId: number; className: string; step: string; revision?: number }>()
const emit = defineEmits<{ select: [key: string]; question: [id: string] }>()
const analysis = shallowRef<ClassAnalysisResponse | null>(null)
const failed = ref(false)
const retry = ref(0)
const list = ref<HTMLElement>()
const hotspots = computed(() => (analysis.value?.data?.step_diagnosis?.hotspots ?? [])
  .filter(hotspot => hotspot.independent > 0 || hotspot.key === props.step))
const trace = computed(() => analysis.value?.data?.step_diagnosis?.trace)
const badges = computed(() => Object.fromEntries(hotspots.value.map(h => [h.key, seventhBadge(trace.value, h.key)])))
const picked = ref('')
const upstream = computed(() => trace.value?.nodes[picked.value])

watch([() => props.sessionId, () => props.className, () => props.revision, retry],
  async ([session, scope], previous, onCleanup) => {
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    failed.value = false
    const refresh = previous[0] === session && previous[1] === scope
    analysis.value = refresh ? null : cachedClassAnalysis(session, scope)
    try {
      if (!analysis.value) {
        const response = await classAnalysisApi.getClassAnalysis(session, controller.signal, scope, 'overview')
        if (controller.signal.aborted) return
        rememberClassAnalysis(session, scope, response)
        analysis.value = response
      }
    } catch {
      if (!controller.signal.aborted) failed.value = true
    }
  }, { immediate: true })

const expandedRepeatedStep = ref<string | null>(null)
function toggleRepeatedStudents(stepKey: string): void {
  expandedRepeatedStep.value = expandedRepeatedStep.value === stepKey ? null : stepKey
}
function openRepeatedStudent(studentId: string, stepKey: string): void {
  openStudentStuckChain(studentId, stepKey, analysis.value?.data?.step_diagnosis?.volume_id)
}
watch([() => props.step, analysis], async () => {
  expandedRepeatedStep.value = null
  await nextTick()
  const row = list.value?.querySelector<HTMLElement>('[aria-selected=true]')
  if (!row || !list.value) return
  const rect = row.getBoundingClientRect()
  const bounds = list.value.getBoundingClientRect()
  if (rect.top < bounds.top) list.value.scrollTop += rect.top - bounds.top
  if (rect.bottom > bounds.bottom) list.value.scrollTop += rect.bottom - bounds.bottom
}, { immediate: true })
function move(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return
  const keys = ['ArrowDown', 'ArrowUp', 'Home', 'End']
  if (!keys.includes(event.key)) return
  const rows = [...(list.value?.querySelectorAll<HTMLButtonElement>('[data-step-key]') ?? [])]
  const index = rows.findIndex(row => row.getAttribute('aria-selected') === 'true')
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1 : index + (event.key === 'ArrowUp' ? -1 : 1)
  event.preventDefault()
  rows[next]?.click()
  rows[next]?.focus()
}
const selectedHotspot = computed(() => hotspots.value.find((entry) => entry.key === props.step) ?? hotspots.value[0] ?? null)
watch(selectedHotspot, step => { picked.value = step?.key ?? '' }, { immediate: true })
const hotspotQuestions = computed(() => {
  const key = selectedHotspot.value?.key
  const rows: { questionId: string; step: KeyStepStats }[] = []
  for (const question of analysis.value?.data?.questions ?? []) {
    for (const step of question.key_steps ?? []) {
      if (Object.values(step.counts).some(Boolean) && step.key_steps.some((target) => target.key === key)) {
        rows.push({ questionId: question.question_id, step })
      }
    }
  }
  return rows.sort((a, b) => (b.step.counts.independent ?? 0) - (a.step.counts.independent ?? 0)
    || a.questionId.localeCompare(b.questionId, 'zh-CN', { numeric: true })
    || a.step.step_id.localeCompare(b.step.step_id, 'en', { numeric: true }))
})
function hotspotRate(independent: number, observed: number): string {
  return formatPercent(observed ? independent / observed : 0)
}

</script>

<template>
  <StatePanel v-if="failed" kind="error" title="暂时无法读取关键步骤" retry-label="重新读取" @retry="retry++" />
  <StatePanel v-else-if="!analysis" kind="loading" title="正在读取关键步骤" />
  <StatePanel v-else-if="!hotspots.length" kind="empty" title="当前范围暂无独立失分的关键步骤" />
  <div v-else class="class-analysis__body">
    <aside class="class-analysis__list" aria-label="关键步骤热点">
      <strong>本场高频卡点 · 按独立失分率排序</strong>
      <div ref="list" class="class-analysis__list-items" role="listbox" aria-label="关键步骤" @keydown="move">
        <div v-for="hotspot in hotspots" :key="hotspot.key" class="class-analysis__hotspot-row">
          <button type="button" role="option"
            class="class-analysis__list-row" :class="{ 'is-selected': hotspot.key === selectedHotspot?.key }"
            :aria-selected="hotspot.key === selectedHotspot?.key" :data-step-key="hotspot.key"
            :tabindex="hotspot.key === selectedHotspot?.key ? 0 : -1"
            @click="emit('select', hotspot.key)">
            <span class="class-analysis__list-head"><strong>{{ hotspot.name }}</strong><span class="class-analysis__list-rate">{{ hotspotRate(hotspot.independent, hotspot.observed) }}</span></span>
            <span class="class-analysis__ratebar class-analysis__ratebar--low" aria-hidden="true"><i :style="{ width: hotspotRate(hotspot.independent, hotspot.observed) }"></i></span>
            <span class="class-analysis__list-meta">独立失分 {{ hotspot.independent }}/{{ hotspot.observed }} 人 · {{ hotspot.questions.length }} 题</span>
            <span v-if="badges[hotspot.key]" :class="['trace-badge', 'trace-' + badges[hotspot.key]?.tone]">{{ badges[hotspot.key]?.label }}</span>
          </button>
          <div class="key-step-repeats" data-testid="key-step-repeats">
            <button :aria-expanded="expandedRepeatedStep === hotspot.key"
              type="button"
              class="key-step-repeats__count app-disclosure app-disclosure--caret"
              :class="{ 'is-empty': !hotspot.repeated_students.length }"
              :disabled="!hotspot.repeated_students.length"
              :title="hotspot.repeated_students.length ? '展开反复卡住的学生名单' : '本关键步骤没有反复卡住的学生'"
              @click.stop="toggleRepeatedStudents(hotspot.key)"
            >其中反复卡住 {{ hotspot.repeated_students.length }} 人</button>
            <Transition name="fx-disclosure">
              <ul v-if="expandedRepeatedStep === hotspot.key" class="key-step-repeats__list">
                <li v-for="student in hotspot.repeated_students" :key="student.student_id">
                  <button type="button" class="key-step-repeats__student app-text-action" @click.stop="openRepeatedStudent(student.student_id, hotspot.key)">
                    {{ student.student_name }}
                  </button>
                  <span>{{ student.fails }} 道小问</span>
                </li>
              </ul>
            </Transition>
          </div>
        </div>
      </div>
    </aside>
    <div v-if="selectedHotspot" v-content-change="selectedHotspot.key" class="class-analysis__detail key-step__detail" data-testid="key-step-detail">
      <header class="class-analysis__detail-header">
        <strong>{{ selectedHotspot.name }}</strong><span>独立失分 {{ selectedHotspot.independent }} / {{ selectedHotspot.observed }} 人</span>
        <span v-if="selectedHotspot.confirmed_ai">其中 {{ selectedHotspot.confirmed_ai }} 人为教师确认总分，步骤为 AI 判断</span>
      </header>
      <template v-if="trace?.paths[selectedHotspot.key]">
        <StepTraceGraph :trace="trace" :root="selectedHotspot.key" :exam="selectedHotspot" :selected="picked"
          :has-semester="!!analysis.data?.step_diagnosis?.volume_id" @select="picked = $event" />
        <p v-if="upstream && picked !== selectedHotspot.key" class="class-analysis__note">
          {{ upstream.name }} · {{ toneLabel[trace.paths[selectedHotspot.key]![picked]!.tone] }} ·
          {{ upstream.observed ? `同册独立失分 ${upstream.independent}/${upstream.observed} 人，与本场卡点共同失分 ${trace.paths[selectedHotspot.key]![picked]!.shared} 人` : '本学期未单独测到' }}
        </p>
      </template>
      <div class="class-analysis__detail-columns">
        <section class="class-analysis__outcome-section key-step__questions" aria-label="涉及的步骤">
          <h3>涉及的步骤</h3>
          <button v-for="row in hotspotQuestions" :key="`${row.questionId}:${row.step.step_id}`" type="button"
            class="key-step__question" @click="emit('question', row.questionId)">
            <span><b class="app-action-label">{{ row.questionId }}</b> · {{ row.step.step_id }} <QuestionHtmlBlock :text="row.step.goal" inline typeset-text /></span>
            <small>独立失分 {{ row.step.counts.independent ?? 0 }} 人 · 受前一步影响 {{ row.step.counts.carried ?? 0 }} 人 · 整题未作答 {{ row.step.counts.blank ?? 0 }} 人</small>
          </button>
        </section>
        <div class="class-analysis__outcome">
          <section class="class-analysis__outcome-section" aria-label="步骤失分情况">
            <h3>失分情况</h3>
            <dl class="key-step__counts">
              <dt>独立失分</dt><dd>{{ selectedHotspot.independent }} 人</dd>
              <dt>受前一步影响</dt><dd>{{ selectedHotspot.carried }} 人</dd>
              <dt>整题未作答</dt><dd>{{ selectedHotspot.blank }} 人</dd>
              <dt>完成且未独立失分</dt><dd>{{ selectedHotspot.observed - selectedHotspot.independent }} 人</dd>
              <dt>AI 判不准</dt><dd>{{ selectedHotspot.uncertain }} 人</dd>
            </dl>
            <p class="class-analysis__note">按学生计，同一学生在本关键步骤多次独立失分只算 1 人。分母只计独立失分或完成的学生。不同题的状态可能重叠，上述人数不相加。</p>
          </section>
          <section class="class-analysis__outcome-section" aria-label="关键步骤错因">
            <h3>错因</h3>
            <p v-if="selectedHotspot.causes_status === 'unclassified'" class="class-analysis__note">本场错因未按步骤归类。</p>
            <p v-else-if="selectedHotspot.causes_status === 'partial'" class="class-analysis__note">部分错因未按步骤归类；下列只统计已有步骤归类的错因。</p>
            <p v-if="selectedHotspot.causes.length" class="class-analysis__note">按已保存错因与当前独立失分学生合并，同一学生同一错法只计 1 人。</p>
            <p v-else-if="selectedHotspot.causes_status !== 'unclassified'" class="class-analysis__note">暂无可关联的已保存错因。</p>
            <ol class="class-analysis__causes">
              <li v-for="cause in selectedHotspot.causes" :key="cause.reason">
                <details class="class-analysis__cause-detail">
                  <summary><span v-if="cause.category" class="class-analysis__cause-tag">{{ cause.category }}</span><QuestionHtmlBlock :text="cause.reason" inline typeset-text /><b>{{ cause.count }} 人</b></summary>
                  <p class="class-analysis__note">涉及 {{ cause.questions.join('、') }}</p>
                  <p v-for="example in cause.examples" :key="example"><strong>阅卷说明：</strong><QuestionHtmlBlock :text="example" inline typeset-text /></p>
                </details>
              </li>
            </ol>
            <details class="class-analysis__cause-category">
              <summary>题库里这一步的已确认典型错法 · {{ selectedHotspot.patterns.length }} 条</summary>
              <ol class="class-analysis__causes"><li v-for="(pattern, index) in selectedHotspot.patterns" :key="index"><QuestionHtmlBlock :text="pattern.pattern" inline typeset-text /><b>{{ pattern.actual ? `实际出现 ${pattern.actual} 次` : '仅预测' }}</b></li></ol>
              <p v-if="!selectedHotspot.patterns.length" class="class-analysis__note">暂无。</p>
            </details>
          </section>
        </div>
      </div>
    </div>
  </div>
</template>
