<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { loadRouteLocation, RouterLink, useRoute, useRouter } from 'vue-router'
import Button from 'tdesign-vue-next/es/button'
import 'tdesign-vue-next/es/menu/style/index.css'
import { ListChecks, Pin, PinOff, Search } from '@lucide/vue'
import { dockPanel, taskCount } from '../../composables/workspace-dock'
import brandMarkUrl from '../../assets/brand-mark.svg'
import { gradingRunRouteDefinition, navigationGroups, scoreImportRouteDefinition, settingsNavigationItems, type WorkspaceRouteDefinition } from '../../navigation'
import { useSessionStore } from '../../stores/session'
import { moveNavigationFocus } from '../../lib/navigation-focus'
import { prepareDestination } from '../../router/warmup'
import AppIcon from './AppIcon.vue'
import ExamContextSwitcher from './ExamContextSwitcher.vue'
import { resolveNavigationTarget } from './navigation-target'

type SidebarMode = 'expanded' | 'rail' | 'drawer'
defineProps<{ open: boolean; mode: SidebarMode; pinned: boolean; collapsible: boolean }>()
const emit = defineEmits<{ navigate: []; toggleCollapse: []; openPalette: []; previewChange: [open: boolean] }>()
const hovered = ref(false)
const keyboardFocused = ref(false)
const contextOpen = ref(false)
watch(() => hovered.value || keyboardFocused.value || contextOpen.value, open => emit('previewChange', open))

function onFocusIn(event: FocusEvent): void {
  keyboardFocused.value = event.target instanceof HTMLElement && event.target.matches(':focus-visible')
}
function onFocusOut(event: FocusEvent): void {
  if (event.currentTarget instanceof HTMLElement && event.relatedTarget instanceof Node
    && event.currentTarget.contains(event.relatedTarget)) return
  keyboardFocused.value = false
}
const route = useRoute()
const router = useRouter()
function prepareRoute(event: Event) {
  const link = event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a.app-sidebar__route-link')
  if (!link) return
  prepareDestination(router, link.pathname)
  void loadRouteLocation(router.resolve(link.pathname)).catch(() => {})
}
const sessionStore = useSessionStore()
const visibleGroups = computed(() => {
  if (sessionStore.currentSession?.kind !== 'zhixue_import') return navigationGroups
  return navigationGroups.map(group => group.id !== 'exam' ? group : {
    ...group, items: group.items.map(item => item.id === 'grading' ? scoreImportRouteDefinition : item),
  })
})
function isActive(item: WorkspaceRouteDefinition): boolean {
  if (route.name === gradingRunRouteDefinition.id) return item.id === 'grading'
  if (route.name === scoreImportRouteDefinition.id) return item.id === 'score-import'
  if (item.id === 'knowledge-overview' && ['knowledge-graph', 'training', 'training-papers', 'student-evidence'].includes(String(route.name))) return true
  if (item.id === 'ai-trace') return route.path === '/settings' && route.query.section === 'log'
  if (item.id === 'settings') return route.path === '/settings'
  return route.path === item.path || route.path.startsWith(`${item.path}/`)
}
const activeKey = computed(() => [...visibleGroups.value.flatMap(group => group.items), ...settingsNavigationItems].find(isActive)?.id ?? '')
function completeNavigation(): void {
  hovered.value = false
  keyboardFocused.value = false
  emit('navigate')
}
</script>

<template>
  <aside id="application-sidebar" class="app-sidebar app-sidebar--tdesign" :class="{ 'is-open': open }" :aria-hidden="open ? undefined : 'true'" :inert="open ? undefined : true" aria-label="应用导航"
    @pointerenter="hovered = $event.pointerType !== 'touch'" @pointerleave="hovered = false" @pointerdown="keyboardFocused = false" @focusin="onFocusIn" @focusout="onFocusOut">
    <RouterLink class="app-sidebar__brand" to="/workbench" aria-label="阅知首页" title="工作台" @click="completeNavigation">
      <span class="app-sidebar__brand-mark" aria-hidden="true"><img :src="brandMarkUrl" alt="" width="34" height="34" /></span>
      <span class="app-sidebar__brand-copy"><strong>阅知</strong><small>阅卷与教学</small></span>
    </RouterLink>
    <ExamContextSwitcher :mode="mode" @navigate="completeNavigation" @open-change="contextOpen = $event" />
    <Button type="button" theme="default" variant="text" class="app-sidebar__link app-sidebar__command" aria-label="快速跳转（Ctrl+K）" aria-keyshortcuts="Control+k Meta+k" aria-haspopup="dialog" title="快速跳转（Ctrl+K）" @click="emit('openPalette')">
      <template #icon><Search :size="18" :stroke-width="1.8" aria-hidden="true" /></template>
      <span>快速跳转</span><kbd aria-hidden="true">Ctrl K</kbd>
    </Button>
    <nav class="app-sidebar__navigation" data-testid="app-navigation" aria-label="主要导航" @pointerover="prepareRoute" @focusin="prepareRoute"
      @keydown="moveNavigationFocus($event, '.app-sidebar__route-link', { vertical: true })">
      <div class="t-default-menu t-menu--light" style="height:100%;width:100%">
        <div class="t-default-menu__inner">
          <div class="t-menu t-menu--scroll">
            <div v-for="group in visibleGroups" :key="group.id" class="t-menu-group">
              <div class="t-menu-group__title">{{ group.label }}</div>
              <div v-for="item in group.items" :key="item.id" class="t-menu__item" :class="{ 't-is-active': activeKey === item.id }">
                <RouterLink class="app-sidebar__route-link" style="z-index: 2" :to="resolveNavigationTarget(item, sessionStore.selectedSessionId)" :aria-label="item.label" :aria-current="isActive(item) ? 'page' : undefined" @click="completeNavigation"><AppIcon :name="item.icon" /><span class="sr-only">{{ item.label }}</span></RouterLink>
                <span class="t-menu__content"><span>{{ item.label }}</span></span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </nav>
    <div class="app-sidebar__settings">
      <Button type="button" theme="default" variant="text" class="app-sidebar__link app-sidebar__tasks"
        aria-label="任务中心" :title="taskCount ? '任务中心 · ' + taskCount + ' 项当前任务' : '任务中心'"
        aria-haspopup="dialog" :aria-expanded="dockPanel === 'tasks'" @click="completeNavigation(); dockPanel = 'tasks'">
        <template #icon><ListChecks :size="18" :stroke-width="1.8" aria-hidden="true" /></template>
        <span>任务中心</span><small v-if="taskCount">{{ taskCount }}</small>
      </Button>
      <nav class="app-sidebar__settings-links" aria-label="设置导航">
        <div class="t-default-menu t-menu--light" style="height:100%;width:100%">
          <div class="t-default-menu__inner">
            <ul class="t-menu t-menu--scroll">
              <li v-for="item in settingsNavigationItems" :key="item.id" class="t-menu__item" :class="{ 't-is-active': activeKey === item.id }">
                <RouterLink class="app-sidebar__route-link" style="z-index: 2" :to="item.path" :aria-label="item.label" :aria-current="isActive(item) ? 'page' : undefined" @click="completeNavigation"><AppIcon :name="item.icon" /><span class="sr-only">{{ item.label }}</span></RouterLink>
                <span class="t-menu__content"><span>{{ item.label }}</span></span>
              </li>
            </ul>
          </div>
        </div>
      </nav>
      <Button v-if="collapsible" type="button" theme="default" variant="text" class="app-sidebar__link app-sidebar__collapse-toggle" :aria-label="pinned ? '自动收起导航' : '固定导航'" :title="pinned ? '离开侧栏后自动收起' : '保持导航展开'" :aria-pressed="pinned" aria-controls="application-sidebar" data-testid="sidebar-collapse-toggle" @click="emit('toggleCollapse')">
        <template #icon><PinOff v-if="pinned" :size="18" :stroke-width="1.8" aria-hidden="true" /><Pin v-else :size="18" :stroke-width="1.8" aria-hidden="true" /></template><span>{{ pinned ? '自动收起导航' : '固定导航' }}</span>
      </Button>
    </div>
  </aside>
</template>
