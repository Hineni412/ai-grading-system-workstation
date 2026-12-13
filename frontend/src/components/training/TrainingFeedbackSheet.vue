<script setup lang="ts">
import { computed } from 'vue'
import type { TrainingFeedback } from '../../api/training'
import { knowledgeLeafLabel } from '../../api/question-bank'
import { formatPercent } from '../../lib/format'
import { masteryDetail, tierOf, TIER_LABELS } from '../knowledge-overview/model'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
const props = defineProps<{ feedback: TrainingFeedback; busy: boolean }>()
const emit = defineEmits<{ replay: []; withdraw: []; openDraft: [id: string] }>()
const questionKeys = computed(() => {
  const keys = (props.feedback.questions ?? [])
    .map(q => String((q.knowledge as { stable_key?: unknown } | undefined)?.stable_key || ''))
    .filter(key => key)
  return keys.length ? keys : null
})
const skillChanges = computed(() => {
  const changes = props.feedback.mastery_changes
  const keys = questionKeys.value
  if (keys) {
    const order = new Map(keys.map((key, index) => [key, index]))
    return changes
      .filter(item => order.has(String(item.stable_key)))
      .sort((a, b) => order.get(String(a.stable_key))! - order.get(String(b.stable_key))!)
  }
  const skills = changes.filter(item => /^(sk_|ki_)/.test(String(item.stable_key)))
  return skills.length ? skills : changes
})
const aggregateChanges = computed(() => props.feedback.mastery_changes.filter(item => !skillChanges.value.includes(item)))
const VOLUME_TOKEN = /^(?:kp|sk|ki)_([a-z0-9]+_[a-z]+_g\d+_(?:upper|lower))_/
const volumeTokenOf = (key: string) => VOLUME_TOKEN.exec(key)?.[1] ?? null
const otherChanges = computed(() => {
  const tokens = new Set((questionKeys.value ?? []).map(volumeTokenOf).filter((t): t is string => Boolean(t)))
  let hidden = 0
  const items = aggregateChanges.value.filter(item => {
    const token = volumeTokenOf(String(item.stable_key))
    if (token && tokens.size && !tokens.has(token)) { hidden += 1; return false }
    return true
  })
  return { items, hidden }
})
function masteryTitle(item: Record<string, unknown>): string { return knowledgeLeafLabel(String(item.display_name || item.stable_key || '训练目标')) }
function masterySnapshot(item: Record<string, unknown>, key: 'mastery_before' | 'mastery_after') {
  const snapshot = item[key] ?? item[key === 'mastery_before' ? 'v2_before' : 'v2_after']
  if (!snapshot || typeof snapshot !== 'object' || !('value' in snapshot) || typeof snapshot.value !== 'number') return null
  return snapshot as NonNullable<Parameters<typeof masteryDetail>[0]> & { value: number }
}
const masteryValue = (snapshot: ReturnType<typeof masterySnapshot>) => snapshot ? formatPercent(snapshot.value) : '暂无'
const changeRows = (items: Record<string, unknown>[]) => items.map(item => ({
  item, before: masterySnapshot(item, 'mastery_before'), after: masterySnapshot(item, 'mastery_after'),
}))
const primaryRows = computed(() => changeRows(skillChanges.value))
const relatedRows = computed(() => changeRows(otherChanges.value.items))
</script>
<template>
  <section class="return-feedback" aria-label="学生训练反馈">
    <p v-if="feedback.status === 'withdrawn'" class="feedback-evidence">本次训练证据已撤回</p>
    <p v-else class="feedback-evidence">已保存 {{ feedback.summary.published_question_count }}/{{ feedback.summary.total_question_count }} 题证据</p>
    <p v-if="feedback.status !== 'complete'" role="status">{{ feedback.summary.message }}</p>
    <AppButton v-if="feedback.status === 'publication_pending'" variant="secondary" :disabled="busy" @click="emit('replay')">安全补发未完成证据</AppButton>
    <table v-if="primaryRows.length" class="app-table feedback-comparison">
      <thead><tr><th scope="col">训练目标</th><th scope="col" class="is-num">训练前</th><th scope="col" class="is-num">训练后</th></tr></thead>
      <tbody>
        <tr v-for="{ item, before, after } in primaryRows" :key="String(item.stable_key)">
          <td>
            <details>
              <summary>{{ masteryTitle(item) }}</summary>
              <p v-if="item.display_name && item.display_name !== masteryTitle(item)">{{ item.display_name }}</p>
              <p v-if="before?.tier">训练前：{{ masteryDetail(before) }}</p>
              <p v-if="after?.tier">训练后：{{ masteryDetail(after) }}</p>
              <p v-if="item.reason">{{ item.reason }}</p>
            </details>
          </td>
          <td class="is-num"><strong>{{ masteryValue(before) }}</strong><small v-if="before?.tier">{{ TIER_LABELS[tierOf(before.tier)] }}</small></td>
          <td class="is-num"><strong>{{ masteryValue(after) }}</strong><small v-if="after?.tier">{{ TIER_LABELS[tierOf(after.tier)] }}</small></td>
        </tr>
      </tbody>
    </table>
    <StatePanel v-if="!primaryRows.length && !relatedRows.length" compact kind="empty" title="暂无本册掌握度变化" />
    <details v-if="relatedRows.length" class="aggregate-feedback">
      <summary>其他相关变化（{{ relatedRows.length }} 项）</summary>
      <table class="app-table"><tbody>
        <tr v-for="{ item, before, after } in relatedRows" :key="String(item.stable_key)">
          <td>{{ masteryTitle(item) }}</td>
          <td class="is-num">{{ before?.tier ? masteryDetail(before) : masteryValue(before) }} → {{ after?.tier ? masteryDetail(after) : masteryValue(after) }}</td>
        </tr>
      </tbody></table>
    </details>
    <p v-if="otherChanges.hidden" class="other-volume-note">另有 {{ otherChanges.hidden }} 项其他册的前置知识变化，未列出</p>
    <div class="return-next-round"><p>下一轮补练：{{ feedback.next_round.message }}</p><AppButton v-if="feedback.next_round.draft_id" variant="secondary" @click="emit('openDraft', feedback.next_round.draft_id)">打开下一轮草稿</AppButton></div>
    <details v-if="feedback.status !== 'withdrawn'" class="feedback-maintenance"><summary>更正</summary><AppButton variant="danger" :disabled="busy" @click="emit('withdraw')">撤回本次证据</AppButton></details>
  </section>
</template>
<style scoped>
.return-feedback{min-width:0;font-size:var(--font-size-dense);line-height:var(--line-height-body);overflow-wrap:anywhere}
p{margin:var(--space-2) 0;color:var(--color-text-secondary)}
.feedback-evidence{margin-top:0;color:var(--color-text-primary);font-weight:var(--font-weight-semibold)}
table{table-layout:fixed;margin-block:var(--space-3)}th,td{vertical-align:top;overflow-wrap:anywhere}
.feedback-comparison th:first-child{width:52%}
.feedback-comparison td strong{font-size:var(--font-size-body);font-variant-numeric:tabular-nums}
.feedback-comparison td small{display:block;color:var(--color-text-secondary);font-size:var(--font-size-caption)}
summary{cursor:pointer}td p{font-size:var(--font-size-caption)}
.aggregate-feedback,.feedback-maintenance{margin-top:var(--space-3);font-size:var(--font-size-caption);color:var(--color-text-secondary)}.feedback-maintenance button{margin-top:var(--space-2)}.return-next-round{margin-top:var(--space-4);padding-top:var(--space-3);border-top:1px solid var(--color-border-default)}
</style>
