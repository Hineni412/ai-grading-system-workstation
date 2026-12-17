<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { BadgeCheck, MessagesSquare, Columns2 } from '@lucide/vue'
import AppButton from '../AppButton.vue'
import AppField from '../AppField.vue'
import FeedbackBanner from '../FeedbackBanner.vue'
import StatePanel, { type StateKind } from '../StatePanel.vue'
import StatusBadge from '../StatusBadge.vue'
import { Input } from '../../ui/input'
import ChoiceBar from './ChoiceBar.vue'
import { statuses } from './examples'

const states = [
  { id: 'empty', label: '空白' }, { id: 'loading', label: '加载中' },
  { id: 'error', label: '失败' }, { id: 'ready', label: '已恢复' },
] as const
const phase = ref<StateKind | 'ready'>('error')
const score = ref<string | number>(2)
const valid = computed(() => score.value !== '' && Number.isFinite(+score.value) && +score.value >= 0 && +score.value <= 3)
const old = ref<string | number>()
const confirmed = ref(false)
let timer: ReturnType<typeof setTimeout>
function retry() {
  phase.value = 'loading'
  timer = setTimeout(() => { phase.value = 'ready' }, 900)
}
function setPhase(next: typeof phase.value) {
  clearTimeout(timer)
  phase.value = next
}
onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <section class="yz-card">
    <div class="yz-head"><h2><BadgeCheck />评分状态</h2></div>
    <div class="yz-line"><StatusBadge v-for="status in statuses" :key="status.tone" v-bind="status" /></div>
  </section>
  <section class="yz-card yz-stack">
    <div class="yz-head"><h2><Columns2 />第 16 题 · 求顶点坐标</h2>
      <StatusBadge v-if="confirmed" v-bind="statuses[1]" />
      <StatusBadge v-else-if="valid && +score !== 3" v-bind="statuses[3]" />
      <StatusBadge v-else v-bind="statuses[2]" />
    </div>
    <div class="yz-pair">
      <div class="yz-tile">
        <AppField id="yz-review" label="教师分值（满分 3 分）" :error="valid ? undefined : '请输入 0–3 分'">
          <template #default="{ inputId, ariaDescribedby, ariaInvalid }">
            <Input :id="inputId" v-model="score" type="number" min="0" max="3" step="any" :disabled="confirmed" :aria-invalid="ariaInvalid"
              :aria-describedby="ariaDescribedby" @input="confirmed = false; old = undefined" />
          </template>
        </AppField>
        <p>由顶点式直接读出顶点坐标 (2, −1)。</p>
      </div>
      <div class="yz-tile yz-ai">
        <div class="yz-head"><StatusBadge v-bind="statuses[0]" /><strong>3 分</strong></div>
        <p>学生将 x = 2 代入原式，得到 y = −1。通过代入法求出正确顶点，也应给满分。</p>
        <AppButton size="small" :disabled="!valid || +score === 3 || confirmed" @click="old = score; score = 3">采用建议</AppButton>
      </div>
    </div>
    <div class="yz-head">
      <div aria-live="polite">{{ confirmed ? '已确认 ' + score + ' 分' : '仅修改示例，不调用模型、不计费。' }}</div>
      <div class="yz-line">
        <AppButton v-if="old !== undefined && !confirmed" @click="score = old; old = undefined">撤销采用</AppButton>
        <AppButton variant="primary" :disabled="!valid" @click="confirmed = !confirmed">{{ confirmed ? '重新编辑' : '确认示例分值' }}</AppButton>
      </div>
    </div>
  </section>
  <section class="yz-card">
    <div class="yz-head"><h2><MessagesSquare />加载与恢复</h2>
      <ChoiceBar :model-value="phase" :options="states" label="加载状态" @update:model-value="setPhase" /></div>
    <div aria-live="polite">
      <FeedbackBanner v-if="phase === 'ready'" tone="success" title="读取成功" description="已恢复 2 条示例批注。" />
      <StatePanel v-else-if="phase === 'error'" kind="error" title="读取批注失败" description="当前修改已保留。" retry-label="重试" compact @retry="retry" />
      <StatePanel v-else-if="phase === 'loading'" kind="loading" title="正在读取批注" compact />
      <StatePanel v-else kind="empty" title="暂无批注" compact />
    </div>
  </section>
</template>
