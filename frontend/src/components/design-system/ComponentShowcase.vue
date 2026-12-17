<script setup lang="ts">
import { computed, ref, watch, nextTick, defineAsyncComponent, onBeforeUnmount } from 'vue'
import { LayoutDashboard, Palette, SquareMousePointer, Table2, BadgeCheck, PanelsTopLeft, RotateCcw, Check, ArrowRight, BookOpen, NotebookPen } from '@lucide/vue'
import PageHeader from './PageHeader.vue'
import AppButton from './AppButton.vue'
import AppIconButton from './AppIconButton.vue'
import StatusBadge from './StatusBadge.vue'
import ChoiceBar from './showcase/ChoiceBar.vue'
import FoundationPanel from './showcase/FoundationPanel.vue'
import ControlPanel from './showcase/ControlPanel.vue'
import SampleDialog from './showcase/SampleDialog.vue'
import StudentSheet from './showcase/StudentSheet.vue'
import ScoreTable from './showcase/ScoreTable.vue'
import { densities, examples, statuses, type Density, type Example } from './showcase/examples'
import brand from '../../assets/brand-mark.svg'
import artwork from '../../assets/workbench-scores.svg'
import './showcase/studio.css'

const ChartPanel = defineAsyncComponent(() => import('./showcase/ChartPanel.vue'))
const ReviewPanel = defineAsyncComponent(() => import('./showcase/ReviewPanel.vue'))
const OverlayPanel = defineAsyncComponent(() => import('./showcase/OverlayPanel.vue'))
const WorkflowPanel = defineAsyncComponent(() => import('./showcase/WorkflowPanel.vue'))
const sections = [
  { id: 'home', label: '设计概览', icon: LayoutDashboard },
  { id: 'theme', label: '配色与排版', icon: Palette },
  { id: 'control', label: '按钮与表单', icon: SquareMousePointer },
  { id: 'table', label: '表格与图表', icon: Table2 },
  { id: 'score', label: '评分与反馈', icon: BadgeCheck },
  { id: 'workflow', label: '阅卷与教学', icon: NotebookPen },
  { id: 'overlay', label: '弹窗与浮动工具', icon: PanelsTopLeft },
] as const
const page = ref<typeof sections[number]['id']>('home')
const density = ref<Density>('compact')
const preview = ref<Example>()
const dialog = ref(false)
const message = ref('')
let dismissTimer: ReturnType<typeof setTimeout>
function notify(text: string) {
  clearTimeout(dismissTimer)
  message.value = text
  dismissTimer = setTimeout(() => { message.value = '' }, 3000)
}
onBeforeUnmount(() => clearTimeout(dismissTimer))
const generation = ref(0)
const current = computed(() => sections.find(x => x.id === page.value)!)
const scroll = ref<HTMLElement>()
const title = ref<HTMLElement>()
const metrics = ref<{ name: string; value: string }[]>([])
const rowHeight = ref('')
async function readMetrics() {
  await nextTick()
  const styles = getComputedStyle(document.documentElement)
  rowHeight.value = styles.getPropertyValue('--yz-row-height').trim()
  metrics.value = ([
    ['页头高度', '--page-header-height'], ['紧凑控件', '--control-height-small'],
    ['表格字号', '--yz-cell-font'], ['面板圆角', '--radius-panel'],
  ] as const).map(([name, key]) => ({ name, value: styles.getPropertyValue(key).trim().replace('px', '') }))
}
watch(density, readMetrics, { immediate: true })
watch(page, () => {
  message.value = ''
  scroll.value?.scrollTo(0, 0)
  title.value?.focus({ preventScroll: true })
}, { flush: 'post' })
function reset() {
  generation.value++
  density.value = 'compact'
  preview.value = undefined
  dialog.value = false
  notify('已重置本页示例')
}
</script>

<template>
  <div class="yz-studio" data-testid="design-system-showcase" :data-yz-density="density">
    <PageHeader title="阅知设计系统">
      <template #back><img :src="brand" width="36" height="36" alt="" /></template>
      <template #meta><span class="yz-version">1.1</span><span>组件展示 · 模拟数据</span></template>
      <template #actions>
        <AppButton size="small" @click="reset"><template #leading><RotateCcw :size="15" /></template>重置示例</AppButton>
      </template>
    </PageHeader>
    <div ref="scroll" class="yz-scroll">
      <div class="yz-layout">
        <aside class="yz-index yz-card">
          <nav aria-label="设计系统章节">
            <button v-for="s in sections" :key="s.id" type="button" :aria-current="page === s.id ? 'page' : undefined"
              @click="page = s.id"><component :is="s.icon" :size="17" />{{ s.label }}</button>
          </nav>
          <div class="yz-index-foot">
            <div class="yz-line"><BookOpen :size="15" />Tone UI 1.2.0</div>
            <p>仅在此页预览样式，业务页面保持原样。</p>
          </div>
        </aside>
        <main :key="generation" class="yz-stack">
          <h2 ref="title" tabindex="-1" class="sr-only">{{ current.label }}</h2>
          <template v-if="page === 'home'">
            <section class="yz-mast">
              <div>
                <span class="yz-kicker">阅知　/　{{ densities.find(d => d.id === density)?.usage }}</span>
                <h2>鸢尾蓝与{{ densities.find(d => d.id === density)?.label }}布局</h2>
                <p>切换信息密度，查看阅卷控件的间距与行高。</p>
              </div>
              <img :src="artwork" alt="" />
              <div class="yz-measures">
                <div v-for="m in metrics" :key="m.name"><b>{{ m.value }}</b> px<span>{{ m.name }}</span></div>
              </div>
            </section>
            <div class="yz-pair">
              <FoundationPanel mini @more="page = 'theme'" />
              <section class="yz-card">
                <div class="yz-head"><h2><SquareMousePointer />操作与状态</h2>
                  <button class="yz-link" @click="page = 'control'">控件示例 <ArrowRight /></button>
                </div>
                <div class="yz-line">
                  <AppButton variant="primary" @click="page = 'score'">
                    <template #leading><Check :size="16" /></template>进入评分复核
                  </AppButton>
                  <AppButton @click="dialog = true">暂存修改</AppButton>
                  <AppIconButton icon="search" label="查看成绩明细" @click="page = 'table'" />
                </div>
                <div class="yz-line yz-statuses">
                  <StatusBadge v-for="item in statuses" :key="item.tone" v-bind="item" />
                </div>
              </section>
            </div>
            <section class="yz-card">
              <div class="yz-head">
                <h2><Table2 />信息密度 <span class="yz-row-size">行高 {{ rowHeight }}</span></h2>
                <ChoiceBar v-model="density" label="信息密度" :options="densities" />
              </div>
              <ScoreTable :rows="examples.slice(0, 7)" @inspect="preview = $event" />
              <div class="yz-head yz-foot">
                <span>点姓名查看示例详情</span>
                <button class="yz-link" @click="page = 'table'">全部成绩与图表 <ArrowRight /></button>
              </div>
            </section>
          </template>
          <FoundationPanel v-else-if="page === 'theme'" />
          <ControlPanel v-else-if="page === 'control'" />
          <ChartPanel v-else-if="page === 'table'" v-model:density="density" @inspect="preview = $event" />
          <ReviewPanel v-else-if="page === 'score'" />
          <WorkflowPanel v-else-if="page === 'workflow'" />
          <OverlayPanel v-else @inspect="preview = examples[0]" />
        </main>
      </div>
    </div>
    <SampleDialog :key="generation" v-model:open="dialog" @confirm="notify('已暂存' + $event + '的示例修改')" />
    <StudentSheet :student="preview" @close="preview = undefined" />
    <div v-if="message" class="yz-toast" role="status">{{ message }}
      <AppIconButton size="compact" icon="close" label="关闭提示" @click="message = ''" />
    </div>
  </div>
</template>
