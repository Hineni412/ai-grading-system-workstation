<script setup lang="ts">
import { computed, nextTick, shallowRef, watch } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { ResultsCenterStudent } from '../../api/results-center'
import CauseDetailDrawer, { type AnswerRoster, type CauseDetailTarget } from './CauseDetailDrawer.vue'
import { currentFindings } from './finding-groups'
import { standoutAnswers, type AnswerSample, type FindingsQuestion } from './overview-findings'
import { formatRate, formatScore } from './results-overview'
import { guideFor } from './results-guide'
import type { CauseLink } from './results-navigation'
import { useFindings } from './useFindings'

const props = defineProps<{
  sessionId: number
  sessionName: string
  importSession?: boolean
  scope: string | null
  revision?: number
  rows: FindingsQuestion[]
  students: ResultsCenterStudent[]
}>()
const emit = defineEmits<{ diagnose: [qid: string]; openCause: [link: CauseLink] }>()
const target = shallowRef<CauseDetailTarget | null>(null)
const losses = (q: FindingsQuestion) => q.structure.partial + q.structure.zero
const frequent = computed(() => props.rows.filter(q => losses(q)).sort((a, b) => losses(b) - losses(a)).slice(0, 2))
const enabled = computed(() => !props.importSession && frequent.value.length > 0)
const { response, failed, retry } = useFindings(() => props.sessionId, () => props.scope, () => props.revision, () => enabled.value)
const guide = computed(() => guideFor(currentFindings(response.value, props.rows, props.students).facts, props.rows))
const standouts = computed(() => standoutAnswers(props.students, props.rows, frequent.value))
watch(() => props.scope, () => { target.value = null })

let drawerTrigger: HTMLElement | null = null
function openRoster(event: MouseEvent, roster: AnswerRoster) {
  drawerTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  target.value = { kind: 'roster', ...roster }
}
function restoreFocus() {
  const trigger = drawerTrigger
  drawerTrigger = null
  void nextTick(() => trigger?.focus({ preventScroll: true }))
}
function openSample(s: AnswerSample, event: MouseEvent) {
  const students = new Map(standouts.value.map(({ student }) => [student.student_id, {
    ...student, examples: {} as Record<string, string[]>,
  }]))
  for (const entry of standouts.value) {
    students.get(entry.student.student_id)!.examples[entry.item.question_id] = [entry.reason]
  }
  openRoster(event, {
    title: '作答亮点', reason: '入选理由', students: [...students.values()],
    initialId: s.student.student_id, questionId: s.item.question_id,
    samples: standouts.value.map(({ student, item }) => ({ studentId: student.student_id, questionId: item.question_id })),
  })
}
</script>

<template>
  <section class="overview__section guide" aria-label="本场重点导览">
    <h2 class="overview__title">本场重点导览</h2>
    <div class="guide__cards">
      <article>
        <h3>值得串讲的头号通病</h3>
        <template v-if="guide.common && guide.link">
          <strong>{{ guide.common.title }}</strong>
          <p>涉及 {{ guide.common.students.length }} 人 · 本场跨题 {{ guide.common.repeat.length }} 人</p>
          <button @click="emit('openCause', guide.link)">查看错因分析 <ChevronRight :size="15" /></button>
        </template>
        <button v-else-if="failed" @click="retry++">错因暂时无法读取，重试</button>
        <p v-else>{{ enabled && !response ? '正在读取本场错因…' : '当前范围暂无明确错因' }}</p>
      </article>
      <article>
        <h3>失分最集中的题</h3>
        <template v-if="guide.question">
          <strong>{{ guide.question.questionId }} · {{ losses(guide.question) }} 人失分</strong>
          <p v-if="guide.single">{{ guide.single.title }} · {{ guide.single.students.length }} 人</p>
          <p v-else>得分率 {{ formatRate(guide.question.rate) }}，当前范围最低</p>
          <button @click="emit('diagnose', guide.question.questionId)">查看试题诊断 <ChevronRight :size="15" /></button>
        </template>
        <p v-else>当前范围暂无已出分题目</p>
      </article>
      <article>
        <h3>作答亮点</h3>
        <button v-for="s in standouts" :key="s.item.review_item_id" aria-haspopup="dialog" :title="s.reason"
          @click="openSample(s, $event)">
          {{ s.item.question_id }} · {{ s.student.student_name }}
          <small>{{ s.item.alternative_solution_detected ? '另一解法' : '后半区答对难题' }} · {{ formatScore(s.item.score_awarded) }} 分</small>
          <ChevronRight :size="15" />
        </button>
        <p v-if="!standouts.length">暂无符合条件的作答亮点</p>
      </article>
    </div>
    <CauseDetailDrawer :session-id="sessionId" :session-name="sessionName" :themes="[]" :target="target"
      :class-name="scope ?? ''" @close="target = null" @restore-focus="restoreFocus" />
  </section>
</template>

<style scoped src="./overview-findings.css"></style>
