<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Activity, CircleAlert, GripHorizontal, GripVertical, History, Move, PanelRight, ShoppingBasket, X } from '@lucide/vue'
import { assemblyBasketOpen, basketSummary, dockPanel, taskCount } from '../../composables/workspace-dock'
import { useDockPosition } from './useDockPosition'
import '../../styles/workspace-dock.css'

const props = defineProps<{
  running: number
  attention: number
  progress: number
  name: string
  hidden: boolean
}>()
const route = useRoute()
const opened = computed(() => !!dockPanel.value)
const tasks = computed(() => dockPanel.value === 'tasks')
const showTasks = computed(() => tasks.value || (!props.hidden && taskCount.value > 0))
const basket = basketSummary
const { root, bar, panel, cards, side, layout, snap, moving, begin, move, end, preventDragClick, togglePosition }
  = useDockPosition(assemblyBasketOpen, opened)
const percent = computed(() => Math.round(props.progress * 100))
const summary = computed(() => props.running + ' 个进行中，' + props.attention + ' 个待处理')
const taskTitle = computed(() => '任务中心 · ' + summary.value + (props.name ? ' · ' + props.name + ' ' + percent.value + '%' : ''))
const basketTitle = computed(() => basket.value ? '组卷篮（B） · ' + basket.value.count + ' 题 · 约 ' + basket.value.minutes + ' 分钟 ' + basket.value.status : '')
const help = '拖动整组，靠近左右边缘自动收纳'
const positionLabel = computed(() => side.value ? '切换为自由浮窗' : '贴到最近的侧边')
const trigger = ref<HTMLElement>()
let returnFocus: HTMLElement | null = null

watch(dockPanel, async (name, previous) => {
  if (name) {
    if (document.activeElement instanceof HTMLElement && !panel.value?.contains(document.activeElement)) {
      returnFocus = document.activeElement
    }
    await nextTick()
    if (name === dockPanel.value) panel.value?.focus({ preventScroll: true })
  } else if (previous && panel.value?.contains(document.activeElement)) {
    await nextTick()
    const target = returnFocus?.offsetWidth ? returnFocus : trigger.value?.offsetWidth ? trigger.value
      : document.querySelector<HTMLElement>('.app-sidebar__tasks, .app-topbar button')
    target?.focus({ preventScroll: true })
  }
}, { immediate: true })
watch(() => route.path, () => { dockPanel.value = null })

function outside(event: PointerEvent) {
  if (!opened.value || !(event.target instanceof Element)) return
  if (root.value?.contains(event.target) || event.target.closest('.app-sidebar__tasks, .app-topbar__tasks')) return
  // Keep the basket behind confirmations and portalled menus opened by its controls.
  if (event.target.closest('.app-shell') && !event.target.closest('[role="dialog"], [role="alertdialog"], [role="menu"]')) {
    dockPanel.value = null
  }
}
function keydown(event: KeyboardEvent) {
  if (event.isComposing || event.defaultPrevented || event.repeat || event.metaKey || event.ctrlKey || event.altKey) return
  const target = event.target instanceof Element ? event.target : null
  if (target?.closest('[role="alertdialog"], [role="menu"], [role="listbox"], [aria-expanded="true"][role="combobox"]')) return
  if (document.querySelector('[aria-modal="true"], [role="dialog"][data-state="open"], [role="alertdialog"]')) return
  if (event.key === 'Escape' && opened.value) {
    event.preventDefault()
    dockPanel.value = null
  } else if (event.key.toLowerCase() === 'b' && basket.value
    && !target?.closest('input,select,textarea,[contenteditable],[role="slider"],.app-select')) {
    event.preventDefault()
    assemblyBasketOpen.value = !assemblyBasketOpen.value
  }
}
onMounted(() => {
  document.addEventListener('pointerdown', outside, true)
  document.addEventListener('keydown', keydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('keydown', keydown)
  dockPanel.value = null
})
</script>

<template>
  <div ref="root" class="workspace-dock" :class="{ 'is-moving': moving, 'has-basket': basket }" :data-side="side"
    @pointermove="move" @pointerup="end" @pointercancel="end" @lostpointercapture="end" @click.capture="preventDragClick">
    <div v-if="snap && !side" class="wd-snap" :data-side="snap" aria-hidden="true">松开贴边</div>
    <aside v-show="basket || showTasks" ref="bar" class="wd-bar" aria-label="浮动工具"
      :style="layout.bar" @pointerdown="begin($event, 'bar')">
      <span class="wd-grip" :title="help"><GripHorizontal v-if="side" :size="18" /><GripVertical v-else :size="18" /></span>
      <button v-if="basket" type="button" class="wd-entry wd-basket" :class="{ 'is-warning': basket.warning }"
        :aria-busy="basket.status === '保存中' || undefined"
        :aria-expanded="assemblyBasketOpen" :aria-label="basketTitle" aria-keyshortcuts="B"
        :title="basketTitle" @click="assemblyBasketOpen = !assemblyBasketOpen">
        <ShoppingBasket :size="21" aria-hidden="true" />
        <span class="wd-name">组卷篮</span>
        <small aria-label="组卷篮摘要">
          <span :class="{ 'sr-only': basket.warning || basket.status === '读取中' }" aria-live="polite">{{ basket.count }}</span>
          <span v-if="basket.warning || basket.status === '读取中'" role="status">{{ basket.status }}</span>
          <template v-else>{{ basket.limit ? '/' + basket.limit : ' 题' }}</template>
        </small>
      </button>
      <i v-if="basket && showTasks" class="wd-separator" />
      <button v-if="showTasks" ref="trigger" type="button" class="wd-entry wd-tasks"
        :aria-expanded="tasks" :aria-label="taskTitle" :title="taskTitle" @click="dockPanel = tasks ? null : 'tasks'">
        <span class="wd-ring" :class="{ 'has-issue': attention }" aria-hidden="true">
          <template v-if="running">
            <svg width="26" height="26" viewBox="0 0 28 28" fill="none" stroke-width="2.7">
              <circle cx="14" cy="14" r="11" stroke="currentColor" opacity=".18" />
              <circle cx="14" cy="14" r="11" pathLength="100" stroke="currentColor" stroke-linecap="round" :stroke-dasharray="percent + ' 100'" />
            </svg>
            <Activity :size="13" />
          </template>
          <CircleAlert v-else-if="attention" :size="20" />
          <History v-else :size="20" />
        </span>
        <span class="wd-name">{{ side ? '任务' : name ? name + ' ' + percent + '%' : '任务中心' }}</span>
        <small v-if="side && taskCount">{{ running || attention }}</small>
        <small v-else-if="!side && attention">{{ attention }} 待处理</small>
      </button>
      <button type="button" class="wd-position" :title="positionLabel" :aria-label="positionLabel" @click="togglePosition">
        <Move v-if="side" :size="16" /><PanelRight v-else :size="16" />
      </button>
    </aside>
    <section ref="panel" :style="layout.panel" :class="['wd-panel', { 'is-basket': assemblyBasketOpen, 'is-closed': !opened }]"
      :role="opened ? 'dialog' : undefined" :tabindex="opened ? -1 : undefined" :aria-labelledby="opened ? 'wd-title' : undefined">
      <header v-if="opened" class="wd-header" :title="help" @pointerdown="begin($event, 'panel')">
        <GripVertical :size="18" class="wd-grip" />
        <h2 id="wd-title">{{ tasks ? '任务中心' : '组卷篮' }}</h2>
        <template v-if="assemblyBasketOpen"><span :title="basket?.title">{{ basket?.title }}</span><kbd>B</kbd></template>
        <slot v-else name="actions" />
        <button type="button" :aria-label="tasks ? '关闭任务中心' : '收起组卷篮'" @click="dockPanel = null"><X :size="18" /></button>
      </header>
      <div v-show="assemblyBasketOpen" id="workspace-basket" class="assembly-basket" />
      <slot v-if="tasks" />
      <aside v-show="!tasks" ref="cards" class="wd-cards" :style="assemblyBasketOpen ? undefined : layout.cards"
        aria-live="polite" aria-relevant="additions" @pointerdown="!opened && begin($event, 'cards')">
        <slot name="cards" />
      </aside>
    </section>
    <slot name="announcement" />
  </div>
</template>
