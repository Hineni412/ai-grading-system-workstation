<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, shallowRef, watch } from 'vue'
import { RouterView, useRoute } from 'vue-router'

import AppSidebar from '../components/shell/AppSidebar.vue'
import AppTopbar from '../components/shell/AppTopbar.vue'
import CommandPalette from '../components/shell/CommandPalette.vue'
import StudentStuckChainDialog from '../components/students/StudentStuckChainDialog.vue'
import TaskCenterDock from '../components/shell/TaskCenterDock.vue'
import { gradingRunRouteDefinition } from '../navigation'
import { useReviewDraftStore } from '../stores/review-drafts'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useSessionStore } from '../stores/session'
import { useJobStore } from '../stores/jobs'
import { examPickerKey } from '../composables/useSessionSwitch'

const route = useRoute()
const questionWorkspace = computed(() => ['/question-bank', '/question-assembly'].includes(route.path))
const sessionStore = useSessionStore()
const draftStore = useReviewDraftStore()
const configStore = useConfigWorkspaceStore()
const curriculumScope = useCurriculumScopeStore()
const jobs = useJobStore()
const SIDEBAR_PINNED_KEY = 'zhiheng.sidebar.pinned'
const hydratingWorkspace = ref(true)
let hydratedConfigSession: number | null = null
const configHydration = shallowRef<Promise<void> | null>(null)

async function hydrateConfigWorkspace(): Promise<void> {
  const id = sessionStore.selectedSessionId
  if (route.path !== '/sessions' || sessionStore.loadState !== 'ready'
    || id === null || hydratedConfigSession === id) return
  if (configStore.sessionId === id && (configStore.editor || configStore.source)) {
    hydratedConfigSession = id
    return
  }
  if (configHydration.value) { await configHydration.value; return hydrateConfigWorkspace() }
  configHydration.value = configStore.hydrateSafeIndex(sessionStore.sessions.map(item => item.id), id)
  try {
    await configHydration.value
    if (sessionStore.selectedSessionId === id) hydratedConfigSession = id
  } finally { configHydration.value = null }
}
const navigationOpen = ref(false)
const narrowNavigation = ref(false)
const paletteOpen = ref(false)
const examPicker = ref(false)
provide(examPickerKey, examPicker)
watch(examPicker, open => { if (open && narrowNavigation.value) navigationOpen.value = true })
/* 桌面默认自动收起，悬停展开不挤动正文；仅固定状态保存在浏览器。 */
const sidebarPinned = ref(localStorage.getItem(SIDEBAR_PINNED_KEY) === '1')
const sidebarPreview = ref(false)
let navigationMediaQuery: MediaQueryList | null = null
const sidebarOpen = computed(() => !narrowNavigation.value || navigationOpen.value)
const sidebarMode = computed<'expanded' | 'rail' | 'drawer'>(() => {
  if (narrowNavigation.value) return 'drawer'
  return sidebarPinned.value || sidebarPreview.value ? 'expanded' : 'rail'
})

function syncNavigationMode(
  mediaQuery: MediaQueryList | MediaQueryListEvent,
): void {
  narrowNavigation.value = mediaQuery.matches
  if (!mediaQuery.matches) navigationOpen.value = false
}

function toggleSidebarCollapse(): void {
  sidebarPinned.value = !sidebarPinned.value
  localStorage.setItem(SIDEBAR_PINNED_KEY, sidebarPinned.value ? '1' : '0')
}

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!draftStore.hasDirtyDrafts && !configStore.hasDirtyEditor) return
  event.preventDefault()
  event.returnValue = ''
}

watch(
  () => route.fullPath,
  async (_next, previous) => {
    navigationOpen.value = false
    if (previous?.split(/[?#]/)[0] === route.path) return
    await nextTick()
    /* 页面过渡期间旧视图仍挂在 DOM（page-leave-active 隐藏待卸载），跳过它取新页标题 */
    const headings = document.querySelectorAll<HTMLElement>('#main-workspace h1')
    const target = [...headings].find(heading => heading.closest('.page-leave-active') === null)
    target?.focus()
  },
)

onMounted(() => {
  navigationMediaQuery = window.matchMedia('(max-width: 900px)')
  syncNavigationMode(navigationMediaQuery)
  navigationMediaQuery.addEventListener('change', syncNavigationMode)
  window.addEventListener('beforeunload', onBeforeUnload)
  void jobs.initialize()
  void sessionStore.initialize().then(async () => {
    if (sessionStore.loadState !== 'ready') return
    await configStore.hydrateSafeIndex(
      sessionStore.sessions.map(({ id }) => id),
      sessionStore.selectedSessionId,
      {}, false,
    )
    if (configStore.sessionId === null && sessionStore.selectedSessionId !== null) {
      configStore.selectSession(sessionStore.selectedSessionId)
    }
    await curriculumScope.initialize()
    const currentSession = sessionStore.currentSession
    if (
      curriculumScope.selectedVolumeId
      && currentSession
      && currentSession.curriculum_volume_id !== curriculumScope.selectedVolumeId
      && !configStore.hasPendingSubmission
      && !configStore.hasDirtyEditor
      && configStore.selectSession(null)
    ) {
      sessionStore.clearSelection()
    }
    await hydrateConfigWorkspace()
  }).finally(() => {
    hydratingWorkspace.value = false
  })
})

watch(
  () => sessionStore.selectedSessionId,
  (sessionId) => {
    if (hydratingWorkspace.value) return
    const previous = configStore.sessionId
    if (configStore.selectSession(sessionId)) {
      hydratedConfigSession = null
      void hydrateConfigWorkspace()
      return
    }
    if (previous === null) sessionStore.clearSelection()
    else sessionStore.selectSession(previous)
  },
)

watch(() => route.path, () => { void hydrateConfigWorkspace() })

watch(
  () => Object.values(jobs.jobs)
    .filter(job => job.job_type === 'grading_run')
    .map(job => `${job.id}:${job.status}:${job.cancel_requested}`).join('|'),
  () => {
    const id = sessionStore.selectedSessionId
    if (id !== null && route.name !== gradingRunRouteDefinition.id) {
      void sessionStore.refreshGradingState(id).catch(() => {})
    }
  },
)

onBeforeUnmount(() => {
  navigationMediaQuery?.removeEventListener('change', syncNavigationMode)
  window.removeEventListener('beforeunload', onBeforeUnload)
})
</script>

<template>
  <div
    class="app-shell"
    :class="[`app-shell--${sidebarMode}`, { 'app-shell--peek': !narrowNavigation && !sidebarPinned && sidebarPreview, 'is-navigation-open': navigationOpen, 'app-shell--question-workspace': questionWorkspace }]"
    data-testid="app-shell"
  >
    <a class="app-topbar__skip-link" href="#main-workspace">跳到主要工作区</a>
    <AppSidebar
      :open="sidebarOpen"
      :mode="sidebarMode"
      :pinned="sidebarPinned"
      :collapsible="!narrowNavigation"
      @navigate="navigationOpen = false; sidebarPreview = false"
      @preview-change="sidebarPreview = $event"
      @toggle-collapse="toggleSidebarCollapse"
      @open-palette="paletteOpen = true"
    />
    <AppTopbar
      :navigation-open="navigationOpen"
      @toggle-navigation="navigationOpen = !navigationOpen"
    />
    <main id="main-workspace" class="main-workspace" tabindex="-1">
      <RouterView v-slot="{ Component }">
        <Transition name="page">
          <component
            :is="Component"
            v-if="Component"
            v-bind="route.path === '/sessions'
              ? { workspaceHydrating: hydratingWorkspace || configHydration !== null }
              : {}"
          />
        </Transition>
      </RouterView>
    </main>
    <CommandPalette v-model:open="paletteOpen" />
    <StudentStuckChainDialog />
    <TaskCenterDock />
  </div>
</template>
