<script setup lang="ts">
import type { Attempt, Exam } from '../../api/cause-analysis'
import { STEP_SOURCE_LABELS, type StepSource } from '../../api/step-diagnosis'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { stateName } from './cause-workspace'

defineProps<{ item: Attempt; exam?: Exam; current?: boolean; anonymous?: boolean }>()
defineEmits<{ paper: [row: Attempt]; question: [qid: string] }>()
function anonymousInk(s: string) {
  // Only short equations, never a free-form transcript, comment or page image.
  return s.length <= 140 && /[=<>≤≥]/.test(s) && !/\d{5}|[a-z]{4}/i.test(s)
    && /^[\d\sxyzabcmtkn+−=÷×*/^()（）,.，:：→<>≤≥√{}²³π°-]+$/i.test(s) ? s : ''
}
</script>

<template>
  <div class="c4-example">
    <div class="c4-line">
      <b class="c4-key">{{ current ? '本场' : exam?.name }} · {{ item.q }}</b>
      <span :class="{ good: item.state === 'met' }">{{ stateName[item.state] }}</span>
      <button v-if="!anonymous" class="c4-link push" @click="$emit('paper', item)">看原卷</button>
      <button v-if="current && !anonymous" class="c4-link" @click="$emit('question', item.q)">看本题 ↗</button>
    </div>
    <div class="c4-formula"><span>作答</span>
      <QuestionHtmlBlock v-if="anonymous ? anonymousInk(item.ink) : item.ink" :text="item.ink" typeset-text wrap />
      <small v-else>{{ anonymous ? '无可匿名展示的算式' : '未保存本步作答文字' }}</small>
    </div>
    <div v-if="item.refs.length || item.goal" class="c4-formula"><span class="good">{{ item.refs.length ? '参考' : '要求' }}</span>
      <QuestionHtmlBlock :text="item.refs.join('，') || item.goal" typeset-text wrap /></div>
    <template v-if="!anonymous">
      <div v-if="item.note && item.note !== item.ink && item.state !== 'met'" class="c4-note">{{ item.note }}</div>
      <details class="c4-source"><summary>{{ item.basis || stateName[item.state] }} · {{ STEP_SOURCE_LABELS[item.source as StepSource] || '历史记录' }}</summary>
        <div>{{ item.name || '未定位步骤' }} · {{ item.kind || (item.state === 'met' ? '完成' : '原因未明') }}</div>
        <div v-if="item.origins.length">原步骤 {{ item.origins.join('、') }}　当前步骤 {{ item.step }}</div>
        <div v-if="item.points.length">判定点 {{ item.points.join('、') }}</div>
        <div v-if="item.version">判定点版本 {{ item.version }}</div>
        <div v-if="item.skill">{{ item.skill }}</div>
      </details>
    </template>
  </div>
</template>
