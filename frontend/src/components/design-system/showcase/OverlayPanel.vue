<script setup lang="ts">
import { ref } from 'vue'
import { ClipboardList, GripVertical, PanelsTopLeft, ShoppingBasket, PanelRight } from '@lucide/vue'
import AppButton from '../AppButton.vue'
import AppIconButton from '../AppIconButton.vue'
import FeedbackBanner from '../FeedbackBanner.vue'
import StatusBadge from '../StatusBadge.vue'
import SampleDialog from './SampleDialog.vue'

defineEmits<{ inspect: [] }>()
const dialog = ref(false)
const danger = ref(false)
const deleted = ref(false)
const message = ref('')
const side = ref<'left' | 'right'>('right')
const active = ref<'tasks' | 'basket'>()
function confirm(scope: string) {
  if (danger.value) deleted.value = true
  message.value = danger.value ? '已删除示例草稿' : '已暂存' + scope + '的示例修改'
}
</script>

<template>
  <section class="yz-card yz-stack">
    <div class="yz-head"><h2><PanelsTopLeft />弹窗与抽屉</h2></div>
    <div class="yz-line">
      <AppButton variant="primary" @click="danger = false; dialog = true">确认暂存</AppButton>
      <AppButton variant="danger" :disabled="deleted" @click="danger = true; dialog = true">删除草稿</AppButton>
      <AppButton @click="$emit('inspect')"><template #leading><PanelRight :size="16" /></template>学生详情</AppButton>
    </div>
    <FeedbackBanner v-if="message" tone="success" :title="message" dismissible @dismiss="message = ''" />
  </section>
  <section class="yz-card">
    <div class="yz-head"><h2><ClipboardList />浮动工具</h2>
      <AppButton size="small" @click="side = side === 'left' ? 'right' : 'left'">贴到{{ side === 'left' ? '右' : '左' }}侧</AppButton>
    </div>
    <div class="yz-stage" :class="{ 'yz-stage-left': side === 'left' }" @keydown.esc="active = undefined">
      <div v-if="active" class="yz-card yz-fly">
        <div class="yz-head"><h2>{{ active === 'tasks' ? '任务中心' : '试卷篮' }}</h2>
          <AppIconButton icon="close" size="small" label="收起面板" @click="active = undefined" /></div>
        <template v-if="active === 'tasks'">
          <div class="yz-head">月考 · 答卷识别 <StatusBadge tone="info" label="进行中" /></div>
          <progress max="100" value="65" aria-label="识别进度 65%" />
          <div class="yz-head">期中考试 · 成绩导出 <StatusBadge tone="success" label="已完成" /></div>
        </template>
        <template v-else><p>第 13 题　解一元二次方程　8 分</p><p>第 16 题　二次函数综合　12 分</p><b>共 2 题 · 20 分</b></template>
      </div>
      <p v-else class="yz-muted">点击侧边图标，查看任务或试卷篮。</p>
      <div class="yz-dock">
        <GripVertical :size="15" />
        <AppIconButton :icon="ClipboardList" label="任务中心" :aria-expanded="active === 'tasks'"
          @click="active = active === 'tasks' ? undefined : 'tasks'" />
        <AppIconButton :icon="ShoppingBasket" label="试卷篮" :aria-expanded="active === 'basket'"
          @click="active = active === 'basket' ? undefined : 'basket'" />
      </div>
    </div>
  </section>
  <SampleDialog v-model:open="dialog" :danger="danger" @confirm="confirm" />
</template>
