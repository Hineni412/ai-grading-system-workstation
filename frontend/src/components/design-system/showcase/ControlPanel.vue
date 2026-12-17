<script setup lang="ts">
import { computed, ref, onBeforeUnmount } from 'vue'
import { Check, ListChecks, SlidersHorizontal, SquareMousePointer } from '@lucide/vue'
import { Checkbox as TCheckbox, Option as TOption } from 'tdesign-vue-next'
import AppButton from '../AppButton.vue'
import AppIconButton from '../AppIconButton.vue'
import AppClassFilter from '../AppClassFilter.vue'
import AppField from '../AppField.vue'
import AppSelect from '../AppSelect.vue'
import AppHelpTooltip from '../AppHelpTooltip.vue'
import StepProgress, { type StepProgressStep } from '../StepProgress.vue'
import FeedbackBanner from '../FeedbackBanner.vue'
import { Input } from '../../ui/input'
import { vSelectInput } from '../../../lib/utils'
import SampleDialog from './SampleDialog.vue'

const exam = ref('九年级数学 · 12 月月考')
const examField = ref<HTMLElement>()
const points = ref<string | number>('13')
const error = computed(() => {
  const n = Number(points.value)
  if (!String(points.value).trim()) return '请填写分值'
  return !Number.isFinite(n) || n < 0 || n > 12 ? '满分 12 分，请输入 0–12 分' : undefined
})
const group = ref<string | null>(null)
const scope = ref('all')
const keep = ref(true)
const dialog = ref(false)
const removed = ref(false)
const feedback = ref('')
const pending = ref(false)
const details = ref(false)
const current = ref('3')
const steps = computed<StepProgressStep[]>(() =>
  ['考试信息', '上传与拆题', '分析并入库', '本场赋分', '样卷题框'].map((label, index) => ({
    id: String(index), label, available: true,
    status: index < +current.value ? 'done' : index === +current.value ? 'in_progress' : 'todo',
  })))
let timer: ReturnType<typeof setTimeout>
function save() {
  pending.value = true
  feedback.value = ''
  timer = setTimeout(() => { pending.value = false; feedback.value = '示例草稿已暂存' }, 950)
}
onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <section class="yz-card yz-stack">
    <div class="yz-head"><h2><SquareMousePointer />按钮与操作</h2>
      <AppHelpTooltip label="按钮状态说明">用鼠标悬停或按 Tab 查看焦点，点击「暂存示例」可体验加载状态。</AppHelpTooltip>
    </div>
    <div class="yz-line">
      <AppButton variant="primary" :loading="pending" :disabled="removed" @click="save"><template #leading><Check :size="16" /></template>暂存示例</AppButton>
      <AppButton @click="details = !details">{{ details ? '收起规则' : '评分规则' }}</AppButton>
      <AppButton variant="ghost" :disabled="removed" @click="points = 12; feedback = '已将示例分值改为 12 分'">采用建议</AppButton>
      <AppButton variant="danger" :disabled="removed || pending" @click="dialog = true">删除草稿</AppButton>
      <AppIconButton icon="search" variant="secondary" label="定位考试名称" @click="examField?.querySelector('input')?.focus()" />
    </div>
    <div class="yz-line">
      <AppButton variant="primary" loading>正在保存</AppButton><AppButton disabled>等待评分依据</AppButton>
      <AppButton variant="disclosure" size="small" :aria-expanded="details" @click="details = !details">更多操作</AppButton>
      <AppButton variant="preview" size="small" @click="details = true">预览规则</AppButton>
    </div>
    <FeedbackBanner v-if="details" tone="info" title="第 16 题" description="本题满分 12 分。顶点式和代入法均可用于求顶点坐标。" />
    <FeedbackBanner v-if="feedback" tone="success" :title="feedback" dismissible @dismiss="feedback = ''" />
  </section>
  <section class="yz-card yz-stack">
    <div class="yz-head"><h2><SlidersHorizontal />输入与选择</h2></div>
    <div class="yz-grid">
      <div ref="examField">
        <AppField id="exam-name" label="考试名称" required>
          <template #default="{ inputId }"><Input :id="inputId" v-model="exam" required /></template>
        </AppField>
      </div>
      <AppField id="example-scope" label="查看范围">
        <template #default="{inputId}">
          <AppSelect :id="inputId" v-model="scope" v-select-input aria-label="查看范围">
            <TOption value="all" label="全部答卷" /><TOption value="review" label="待复核答卷" />
            <TOption value="done" label="已确认答卷" />
          </AppSelect>
        </template>
      </AppField>
      <AppField id="teacher-score" label="本题得分" :error="error" required>
        <template #default="{inputId, ariaDescribedby, ariaInvalid}">
          <Input :id="inputId" v-model="points" type="number" min="0" max="12" step="0.5"
            required :aria-invalid="ariaInvalid" :aria-describedby="ariaDescribedby" />
        </template>
      </AppField>
      <AppField id="student-name" label="当前学生" data-testid="disabled-field">
        <template #default="{inputId}"><Input :id="inputId" model-value="何颂文" disabled /></template>
      </AppField>
    </div>
    <div class="yz-line"><AppClassFilter v-model="group" :classes="['1', '2', '3']" />
      <TCheckbox v-model="keep">保留批注</TCheckbox></div>
  </section>
  <section class="yz-card">
    <div class="yz-head"><h2><ListChecks />考试配置步骤</h2></div>
    <StepProgress :steps="steps" :current="current" @select="current = $event" />
  </section>
  <SampleDialog v-model:open="dialog" danger @confirm="removed = true; feedback = '已删除示例草稿'" />
</template>
