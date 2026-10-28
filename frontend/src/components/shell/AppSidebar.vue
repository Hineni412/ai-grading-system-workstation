<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { Menu, MenuGroup, MenuItem, Button } from 'tdesign-vue-next'
import { PanelLeftClose, PanelLeftOpen, Search } from '@lucide/vue'
import brandMarkUrl from '../../assets/brand-mark.svg'
import { gradingRunRouteDefinition, navigationGroups, scoreImportRouteDefinition, settingsNavigationItems, type WorkspaceRouteDefinition } from '../../navigation'
import { useSessionStore } from '../../stores/session'
import AppIcon from './AppIcon.vue'
import ExamContextSwitcher from './ExamContextSwitcher.vue'
import { resolveNavigationTarget } from './navigation-target'

type SidebarMode = 'expanded' | 'rail' | 'drawer'
defineProps<{ open: boolean; mode: SidebarMode; collapsible: boolean }>()
const emit = defineEmits<{ navigate: []; toggleCollapse: []; openPalette: [] }>()
const route = useRoute()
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
  if (item.id === 'knowledge-overview' && ['knowledge-graph', 'training', 'student-evidence'].includes(String(route.name))) return true
  if (item.id === 'ai-trace') return route.path === '/settings' && route.query.section === 'log'
  if (item.id === 'settings') return route.path === '/settings'
  return route.path === item.path || route.path.startsWith(`${item.path}/`)
}
const activeKey = computed(() => [...visibleGroups.value.flatMap(group => group.items), ...settingsNavigationItems].find(isActive)?.id ?? '')
function completeNavigation(): void { emit('navigate') }
</script>

<template>
  <aside id="application-sidebar" class="app-sidebar app-sidebar--tdesign" :class="{ 'is-open': open }" :aria-hidden="open ? undefined : 'true'" :inert="open ? undefined : true" aria-label="应用导航">
    <RouterLink class="app-sidebar__brand" to="/workbench" aria-label="阅知首页" @click="completeNavigation">
      <span class="app-sidebar__brand-mark" aria-hidden="true"><img :src="brandMarkUrl" alt="" width="34" height="34" /></span>
      <span class="app-sidebar__brand-copy"><strong>阅知</strong><small>阅卷与教学</small></span>
    </RouterLink>
    <ExamContextSwitcher :mode="mode" @navigate="emit('navigate')" />
    <Button type="button" theme="default" variant="text" class="app-sidebar__link app-sidebar__command" aria-label="快速跳转（Ctrl+K）" title="快速跳转（Ctrl+K）" @click="emit('openPalette')">
      <template #icon><Search :size="18" :stroke-width="1.8" aria-hidden="true" /></template><span>快速跳转</span>
    </Button>
    <nav class="app-sidebar__navigation" data-testid="app-navigation" aria-label="主要导航">
      <Menu :value="activeKey" :collapsed="mode === 'rail'" :width="['100%', '100%']">
        <MenuGroup v-for="group in visibleGroups" :key="group.id" :title="group.label">
          <MenuItem v-for="item in group.items" :key="item.id" :value="item.id">
            <!-- 显式内联层级，防止 TDesign 涟漪在 pointerdown 时把直接子元素改成 z-index:1。 -->
            <template #icon><RouterLink class="app-sidebar__route-link" style="z-index: 2" :to="resolveNavigationTarget(item, sessionStore.selectedSessionId)" :aria-label="item.label" :aria-current="isActive(item) ? 'page' : undefined" @click="completeNavigation"><AppIcon :name="item.icon" /><span class="sr-only">{{ item.label }}</span></RouterLink></template>
            <span>{{ item.label }}</span>
          </MenuItem>
        </MenuGroup>
      </Menu>
    </nav>
    <div class="app-sidebar__settings">
      <nav class="app-sidebar__settings-links" aria-label="设置导航">
        <Menu :value="activeKey" :collapsed="mode === 'rail'" :width="['100%', '100%']">
          <MenuItem v-for="item in settingsNavigationItems" :key="item.id" :value="item.id">
            <template #icon><RouterLink class="app-sidebar__route-link" style="z-index: 2" :to="item.path" :aria-label="item.label" :aria-current="isActive(item) ? 'page' : undefined" @click="completeNavigation"><AppIcon :name="item.icon" /><span class="sr-only">{{ item.label }}</span></RouterLink></template>
            <span>{{ item.label }}</span>
          </MenuItem>
        </Menu>
      </nav>
      <Button v-if="collapsible" type="button" theme="default" variant="text" class="app-sidebar__link app-sidebar__collapse-toggle" :aria-label="mode === 'expanded' ? '收起导航' : '展开导航'" :aria-expanded="mode === 'expanded'" aria-controls="application-sidebar" data-testid="sidebar-collapse-toggle" @click="emit('toggleCollapse')">
        <template #icon><PanelLeftClose v-if="mode === 'expanded'" :size="18" :stroke-width="1.8" aria-hidden="true" /><PanelLeftOpen v-else :size="18" :stroke-width="1.8" aria-hidden="true" /></template><span>{{ mode === 'expanded' ? '收起导航' : '展开导航' }}</span>
      </Button>
    </div>
  </aside>
</template>
