<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown } from '@lucide/vue'
import type { AssemblyCandidate } from '../../api/assembly'
import AssemblyPopover from './AssemblyPopover.vue'

const props = defineProps<{
  candidate: AssemblyCandidate & { hint?: string }
  covered?: number
  after?: number
  replacing?: boolean
}>()
const active = defineModel<string>({ required: true })
const c = computed(() => props.candidate)
const tierNames = { support: '辅导', lower: '中下', upper: '中上', top: '培优', unknown: '未分层' }
const tiers = computed(() => Object.entries(tierNames).flatMap(([key, label]) => {
  const count = c.value.coverage_by_tier?.[key]
  return count ? [{ key, label, count }] : []
}))
const hasCounts = computed(() => c.value.core_count != null && c.value.buffer_count != null)
const purposes = computed(() => [
  { name: '补弱', count: c.value.remediation_student_count },
  { name: '巩固', count: c.value.consolidation_student_count },
  { name: '新练习', count: c.value.new_practice_student_count },
].filter(item => item.count))
</script>

<template>
  <div class="ca-candidate-foot">
    <span class="ca-suitable">适合 <b>{{ c.suitable_student_count ?? '—' }}</b> 人</span>
    <span v-if="c.remediation_student_count" class="ca-figure">补弱 {{ c.remediation_student_count }}</span>
    <span v-if="hasCounts" class="ca-figure">核心 {{ c.core_count }} / 缓冲 {{ c.buffer_count }}</span>
    <span v-if="c.extended_count" class="ca-recent">分层放宽 {{ c.extended_count }}</span>
    <span v-if="c.exam_frequency != null" class="ca-figure" title="有记录的期中、期末同目标同难度档覆盖率均值">
      考频 {{ Math.round(c.exam_frequency * 100) }}%
    </span>
    <span v-if="c.differentiated" class="ca-badge">分层选用</span>
    <span v-if="c.recent_student_count" class="ca-recent">近期有 {{ c.recent_student_count }} 人练过</span>
    <span v-if="c.teacher_checked" class="ca-verified">教师已核对</span>
    <span v-if="c.hint" class="ca-badge ca-candidate-hint">{{ c.hint }}</span>
    <slot />
    <div v-if="covered != null && after != null" class="ca-candidate-gain">
      <template v-if="replacing">换题后补弱覆盖 <b>{{ after }}</b> 人</template>
      <template v-else>补弱再覆盖 <b>{{ after - covered }}</b> 人 · 共 {{ after }} 人</template>
    </div>
    <div class="ca-candidate-controls">
    <AssemblyPopover v-model="active" :name="'tiers-' + c.question_id" label="分层明细" trigger-class="ca-tier-trigger" hover>
      <template #trigger>分层明细 <ChevronDown :size="14" aria-hidden="true" /></template>
      <h3>分层明细 · 适合 {{ c.suitable_student_count ?? '—' }} 人</h3>
      <div v-if="purposes.length" class="ca-purposes">
        <span v-for="purpose in purposes" :key="purpose.name">{{ purpose.name }} <b>{{ purpose.count }}</b> 人</span>
      </div>
      <template v-if="tiers.length">
        <div class="ca-tier-track" aria-hidden="true">
          <i v-for="tier in tiers" :key="tier.key" :class="'ca-tier-' + tier.key" :style="{ flex: tier.count }" />
        </div>
        <div class="ca-tier-labels">
          <span v-for="tier in tiers" :key="tier.key"><i :class="'ca-tier-' + tier.key" />{{ tier.label }} {{ tier.count }}</span>
        </div>
      </template>
      <p v-else>这道题暂无分层人数。</p>
      <p>核心适合指难度在个人适合范围内，边界缓冲指超出上下界半级以内。
        <template v-if="c.extended_count">另有 {{ c.extended_count }} 人按分层选用放宽难度范围。</template>
      </p>
    </AssemblyPopover>
    <slot name="actions" />
    </div>
  </div>
</template>
