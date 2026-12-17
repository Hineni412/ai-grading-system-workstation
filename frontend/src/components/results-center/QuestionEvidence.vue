<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import type { ResultsCenterStudent } from '../../api/results-center'
import { fetchReviewItems } from '../../api/review'
import { loadReviewRubric } from '../review/review-rubric-cache'
import { stateNames, type FindingScope } from './finding-groups'
import { firstLossSteps } from './overview-findings'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'

const props = defineProps<{
  sessionId: number
  sessionName: string
  className: string
  questionId: string
  questionType?: string | null
  partial: number
  firstLossTarget?: HTMLElement | null
  students: ResultsCenterStudent[]
  findings: FindingScope | null
  failed: boolean
  revision?: number
}>()
defineEmits<{ retry: [] }>()

type Steps = ReturnType<typeof firstLossSteps>
const target = shallowRef<CauseDetailTarget | null>(null)
const statuses = computed(() => props.findings?.statuses.get(props.questionId))
const steps = shallowRef<Steps>([])
const located = computed(() => steps.value.reduce((sum, step) => sum + step.members.length, 0))
const retry = ref(0)
const unavailable = ref(false)
const loading = ref(false)
const eligible = computed(() => props.partial > 0 && ![
  'choice', 'single_choice', 'multiple_choice', 'judgement', 'true_false', 'fill_blank', 'combined',
].includes(props.questionType ?? ''))
let trigger: HTMLElement | null = null
function restoreFocus() {
  trigger?.focus({ preventScroll: true })
  trigger = null
}

function show(event: MouseEvent, reason: string, students: ResultsCenterStudent[]) {
  if (!students.length) return
  trigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  target.value = { kind: 'roster', title: props.questionId + ' 作答', reason, questionId: props.questionId,
    initialId: students[0]!.student_id, students }
}

// 只保留按当前成绩核实后的名单，切题不保存原始复核记录。
const cache = new Map<string, Promise<Steps>>()
watch([() => props.sessionId, () => props.revision, () => props.students], () => cache.clear(), { flush: 'sync' })

async function locate(session: number, question: string, students: ResultsCenterStudent[]) {
  const rubric = await loadReviewRubric(session, question)
  if (!rubric?.points.length) return []
  const items = await fetchReviewItems(session, question, { scope: 'all' })
  return firstLossSteps(rubric, items, students)
}

watch([() => props.sessionId, () => props.questionId, () => props.students, () => props.revision, eligible, retry],
  async ([session, question, students, , enabled], _, cleanup) => {
    steps.value = []
    target.value = null
    unavailable.value = false
    loading.value = enabled
    if (!enabled) return
    let active = true
    cleanup(() => { active = false })
    const request = cache.get(question) ?? locate(session, question, students)
    cache.set(question, request)
    try {
      const rows = await request
      if (active) steps.value = rows
    } catch {
      if (cache.get(question) === request) cache.delete(question)
      if (active) unavailable.value = true
    } finally {
      if (active) loading.value = false
    }
  }, { immediate: true })
</script>

<template>
  <Teleport :to="firstLossTarget ?? 'body'" :disabled="!firstLossTarget">
  <section v-if="eligible" class="class-analysis__outcome-section" aria-label="首次失分步骤">
    <h3>首次失分步骤</h3>
    <span v-if="loading" class="class-analysis__note">正在核对逐步评分…</span>
    <button v-else-if="unavailable" class="app-text-action" @click="retry++">暂时无法读取，重试</button>
    <template v-else>
      <p class="class-analysis__note">部分得分 {{ partial }} 人，能定位 {{ located }} 人。沿用前错和记录不完整的步骤不计。</p>
      <div class="class-analysis__score-list">
        <button v-for="({ point, members }, i) in steps" :key="i" class="class-analysis__score-chip"
          :title="point.core_goal" :disabled="!members.length" @click="show($event, point.core_goal || point.step_id, members)">
          第 {{ i + 1 }} 步 <b>{{ members.length }} 人</b>
        </button>
      </div>
    </template>
  </section>
  </Teleport>
  <section v-if="statuses || failed" class="class-analysis__outcome-section" aria-label="作答状态">
    <h3>作答状态</h3>
    <button v-if="failed" class="app-text-action" @click="$emit('retry')">作答状态暂时无法读取，重试</button>
    <div v-else-if="statuses" class="class-analysis__score-list">
      <button v-for="(label, key) in stateNames" :key="key" class="class-analysis__score-chip"
        :disabled="!statuses.get(key)?.length" @click="show($event, label, statuses.get(key) ?? [])">
        {{ label }} <b>{{ statuses.get(key)?.length ?? 0 }} 人</b>
      </button>
    </div>
  </section>
  <CauseDetailDrawer :session-id="sessionId" :session-name="sessionName" :class-name="className"
    :themes="[]" :target="target" @close="target = null" @restore-focus="restoreFocus" />
</template>
