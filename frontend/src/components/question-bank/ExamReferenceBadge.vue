<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import StatusBadge from '../design-system/StatusBadge.vue'
import type { ExamAssessment, ExamSameTypeMatch } from '../../api/question-bank'
const props = defineProps<{ assessment?: ExamAssessment | null; compact?: boolean }>()
const first = computed(() => props.assessment?.matches?.[0] ?? null)
const sameType = computed(() => props.assessment?.same_type ?? null)
const sameTypeFirst = computed(() => sameType.value?.matches?.[0] ?? null)
const visible = computed(() => {
  const assessment = props.assessment
  return assessment != null && (assessment.status !== 'ordinary' || assessment.same_type != null)
})
function gapText(match: ExamSameTypeMatch): string {
  if (match.relation === '待核对' || match.difficulty_gap === null) return '难度待核对'
  if (match.relation === '相当') return '难度相当'
  return `${match.relation} ${match.difficulty_gap > 0 ? '+' : '−'}${Math.abs(match.difficulty_gap).toFixed(1)}`
}
const sameTypeSummary = computed(() => {
  const info = sameType.value
  const lead = sameTypeFirst.value
  if (!info || !lead) return ''
  const position = lead.position || `第 ${lead.question_number} 题`
  const target = info.reference_count > 1
    ? `${info.reference_count} 套中 ${info.paper_count} 套 · 最近 ${lead.year ?? '年份待核对'} ${position}`
    : `${lead.year ?? '年份待核对'} ${position}`
  return `深圳同型 · ${target} · ${gapText(lead)}`
})
const matchedSummary = computed(() => {
  const assessment = props.assessment
  if (!assessment) return ''
  const base = first.value?.position
    ? `≈ 深圳 ${first.value.year ?? '年份待核对'} ${first.value.position}`
    : '符合深圳参考'
  return `${sameType.value ? '' : '考点相近 · '}${base} · 对应 ${assessment.matched_paper_count}/${assessment.reference_count} 套`
})
const selectionNote = computed(() => {
  const assessment = props.assessment
  if (!assessment) return ''
  if (assessment.status === 'unmatched') return `${assessment.reason.replace('（仅供浏览）', '')} · 仍可按本学期内容和难度选题`
  if (assessment.status === 'pending') return `${assessment.reason} · 学期选题仍按资料、内容和难度判断`
  return assessment.reason
})
function candidateDifficulty(match: ExamSameTypeMatch): number | null {
  if (match.reference_difficulty === null || match.difficulty_gap === null) return null
  return Math.round((match.reference_difficulty + match.difficulty_gap) * 10) / 10
}
function difficultyText(value: number | null): string {
  return value === null ? '待核对' : String(value)
}
const referenceRows = computed(() => {
  const rows = new Map<string, { match: ExamSameTypeMatch | ExamAssessment['matches'][number]; notes: string[] }>()
  for (const match of sameType.value?.matches ?? []) {
    rows.set(`${match.paper_id}:${match.question_id}`, {
      match, notes: [`参照难度 ${difficultyText(match.reference_difficulty)} · 本题难度 ${difficultyText(candidateDifficulty(match))} · ${gapText(match)}`],
    })
  }
  for (const match of props.assessment?.matches ?? []) {
    const key = `${match.paper_id}:${match.question_id}`
    const row = rows.get(key)
    if (row) row.notes.push(match.reason)
    else rows.set(key, { match, notes: [match.reason] })
  }
  return [...rows.values()]
})
</script>
<template>
  <div v-if="visible && assessment" class="exam-reference-badge" :class="{ 'is-matched': assessment.status === 'matched' }">
    <details v-if="compact && assessment.status === 'matched'" class="exam-reference-badge__compact">
      <summary><StatusBadge tone="success" label="深圳考情优先" /> {{ sameTypeSummary || matchedSummary }}</summary>
      <p v-if="sameType">考点相近 · 对应 {{ assessment.matched_paper_count }}/{{ assessment.reference_count }} 套</p>
      <p v-for="{ match, notes } in referenceRows" :key="`${match.paper_id}:${match.question_id}`"><RouterLink :to="{ path: '/question-bank', query: { tab: 'paper', paper: match.paper_id, question: match.question_id } }">{{ match.year ?? '年份待核对' }} · {{ match.position || `第 ${match.question_number} 题` }}</RouterLink> · {{ notes.join(' · ') }}</p>
    </details>
    <template v-else>
    <StatusBadge v-if="assessment.status === 'matched'" tone="success" label="深圳考情优先" title="符合深圳中考参照；通过教学范围、题型和学生适合难度检查后优先" />
    <details v-if="sameType" class="exam-reference-badge__same-type">
      <summary><span class="exam-reference-badge__same-chip">{{ sameTypeSummary }}</span></summary>
      <p v-for="match in sameType.matches" :key="`same:${match.paper_id}:${match.question_id}`"><RouterLink :to="{ path: '/question-bank', query: { tab: 'paper', paper: match.paper_id, question: match.question_id } }">{{ match.year ?? '年份待核对' }} · {{ match.position || `第 ${match.question_number} 题` }}</RouterLink>：参照难度 {{ difficultyText(match.reference_difficulty) }} · 本题难度 {{ difficultyText(candidateDifficulty(match)) }} · {{ gapText(match) }}</p>
    </details>
    <details v-if="assessment.status === 'matched'">
      <summary>{{ matchedSummary }}</summary>
      <p v-for="match in assessment.matches" :key="`${match.paper_id}:${match.question_id}`"><RouterLink :to="{ path: '/question-bank', query: { tab: 'paper', paper: match.paper_id, question: match.question_id } }">{{ match.year ?? '年份待核对' }} · {{ match.position || `第 ${match.question_number} 题` }}</RouterLink>：{{ match.reason }}</p>
    </details>
    <span v-else-if="assessment.status !== 'ordinary'">{{ selectionNote }}<template v-if="assessment.status === 'reference'"> · 可手动选入</template></span>
    </template>
  </div>
</template>
<style scoped>
.exam-reference-badge { padding: 8px 12px; color: var(--color-text-secondary); font-size: var(--font-size-caption); line-height: 1.6; }
.exam-reference-badge summary { cursor: pointer; width: fit-content; }
.exam-reference-badge p { margin: 6px 0; }
.exam-reference-badge.is-matched { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; }
.exam-reference-badge__same-chip { display: inline-block; padding: 1px 8px; border-radius: var(--radius-tag); background: var(--color-accent-subtle); color: var(--color-accent); font-weight: 600; }
.exam-reference-badge__same-type > summary { list-style: none; }
.exam-reference-badge__same-type > summary::after { content: ' ▾'; color: var(--color-text-muted); font-weight: 400; }
.exam-reference-badge__same-type[open] > summary::after { content: ' ▴'; }
</style>
