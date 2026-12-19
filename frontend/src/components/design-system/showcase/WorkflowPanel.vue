<script setup lang="ts">
import { computed, ref } from 'vue'
import { BookOpen, Check, NotebookPen, Plus } from '@lucide/vue'
import StepProgress, { type StepProgressStep } from '../StepProgress.vue'
import AppButton from '../AppButton.vue'
import StatusBadge from '../StatusBadge.vue'
import ReviewStepNotes from '../../review/ReviewStepNotes.vue'
import { provideStepFocus } from '../../results-center/step-focus'
import type { StepMark } from '../../results-center/step-marks'
import QuestionHtmlBlock from '../../question-bank/QuestionHtmlBlock.vue'

const { active, select } = provideStepFocus(() => 'sample')
const current = ref('review')
const steps: StepProgressStep[] = [
  { id: 'preflight', label: '答卷与预检', status: 'done', available: true },
  { id: 'grading', label: '批改', status: 'done', available: true },
  { id: 'review', label: '复核', status: 'in_progress', available: true },
]
const inBasket = ref(false)
const answer = ref(false)
const reason = '漏掉售价的取值范围'
const marks: StepMark[] = [2, 3].map(index => ({
  key: 'Q15::S' + index, index, stepId: 'S' + index, partId: 'Q15',
  goal: index === 2 ? '判断增减性' : '求区间内最大值',
  maxScore: index === 2 ? 3 : 4, aiScore: index === 2 ? 2 : 0,
  displayScore: index === 2 ? 2 : 0, achievement: index === 2 ? 'partial' : 'none',
  brief: reason, fullText: reason, carriedFrom: null, teacherOverride: false,
  box: index === 2 ? { page: 'back', x: .06, y: .4, w: .56, h: .25 } : null,
  tone: 'danger',
}))
const focused = computed(() => marks.find(mark => mark.key === active.value))
const breakdown = [
  { name: '满分', value: 12, color: 'var(--yz-series-good)' },
  { name: '部分得分', value: 20, color: 'var(--yz-series-partial)' },
  { name: '零分', value: 5, color: 'var(--yz-series-zero)' },
  { name: '未考查', value: 3, color: 'var(--yz-series-unknown)' },
]
</script>

<template>
  <div class="yz-workflow yz-stack">
    <section class="yz-card yz-stack">
      <div class="yz-head">
        <h2><NotebookPen />随堂测验</h2>
        <StepProgress :steps="steps" :current="current" @select="current = $event" />
      </div>
      <div v-if="current === 'preflight'" class="yz-line">
        <StatusBadge tone="success" label="已核对" /> 扫描 4 页，正反面配对成功，共 2 份答卷
      </div>
      <div v-else-if="current === 'grading'" class="yz-line">
        <StatusBadge tone="ai" label="AI 已评" /> 已评分 12 项
        <StatusBadge tone="warning" label="待复核 1 项" />
        <AppButton size="small" @click="current = 'review'">去复核</AppButton>
      </div>
      <template v-else>
        <div class="yz-head">
          <strong>第 15 题 · 销售利润问题</strong>
          <div class="yz-line"><StatusBadge tone="ai" label="AI 5 / 10" /><StatusBadge tone="teacher" label="教师复核中" /></div>
        </div>
        <div class="yz-tile">
          <p>①　y = (x − 20)(100 − 2x)</p>
          <button type="button" class="evidence" :aria-pressed="!!focused?.box" @click="select('Q15::S2')">②　y = −2(x − 35)² + 450</button>
          <span v-if="focused" class="detail">{{ focused.goal }} · {{ focused.box ? '已定位笔迹' : '未定位笔迹' }}</span>
        </div>
        <ReviewStepNotes :marks="marks" />
      </template>
    </section>
    <section class="yz-card yz-stack">
      <div class="yz-head"><h2><BookOpen />题卡与得分分布</h2>
        <AppButton size="small" :variant="inBasket ? 'secondary' : 'primary'" :aria-pressed="inBasket" @click="inBasket = !inBasket">
          <template #leading><Check v-if="inBasket" :size="14" /><Plus v-else :size="14" /></template>
          {{ inBasket ? '已加入试卷篮' : '加入试卷篮' }}
        </AppButton>
      </div>
      <div class="question-heading">
        <strong class="question-number">第 15 题</strong>
        <span class="question-meta">解答题　难度 5.5</span>
      </div>
      <QuestionHtmlBlock text="某商品的进价为每件 20 元，售价为 x 元时日销量为 (100 − 2x) 件。已知 20 ≤ x ≤ 32，求日利润最大时的售价和最大日利润。" wrap typeset-text />
      <div class="yz-line">
        <AppButton size="small" variant="secondary" :aria-expanded="answer" @click="answer = !answer">{{ answer ? '收起解析' : '展开解析' }}</AppButton>
        <span v-if="answer">抛物线在给定区间上递增。售价为 32 元时，日利润最大，为 432 元。</span>
      </div>
      <div class="bar" aria-hidden="true"><span v-for="item in breakdown" :key="item.name" :style="{ flex: item.value, background: item.color }" /></div>
      <div class="yz-line"><span v-for="item in breakdown" :key="item.name"><i :style="{ background: item.color }" />{{ item.name }}　{{ item.value }} 人</span></div>
    </section>
  </div>
</template>

<style scoped>
.yz-workflow { font-size: var(--font-size-body); font-variant-numeric: tabular-nums; }
.yz-workflow .yz-tile { background: var(--yz-wash); }
.yz-tile p { margin: 0 0 var(--space-2); }
.evidence { background: var(--color-bg-surface); border: 1px solid var(--color-border-strong); border-radius: var(--radius-tag); padding: 4px 8px; cursor: pointer; }
.evidence[aria-pressed=true] { color: var(--color-danger); border-color: currentColor; }
.detail { color: var(--color-text-secondary); margin-left: var(--space-3); }
.bar { display: flex; gap: 2px; height: 12px; overflow: hidden; border-radius: var(--radius-tag); }
i { display: inline-block; width: 10px; height: 10px; margin-right: 6px; border-radius: 2px; }
</style>
