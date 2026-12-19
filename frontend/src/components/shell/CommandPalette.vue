<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  DialogContent,
  DialogOverlay,
  DialogPortal,
  DialogRoot,
  DialogTitle,
  ListboxContent,
  ListboxFilter,
  ListboxGroup,
  ListboxGroupLabel,
  ListboxItem,
  ListboxRoot,
  VisuallyHidden,
} from 'reka-ui'
import { ListChecks, Search } from '@lucide/vue'
import { dockPanel } from '../../composables/workspace-dock'

import type { SessionSummary } from '../../api/sessions'
import { restoreOverlayFocus } from '../../lib/utils'
import { formatSessionDate } from '../../lib/session-date'
import { confirmRequest } from '../../composables/useConfirm'
import { useSessionStore } from '../../stores/session'
import { useSessionSwitch } from '../../composables/useSessionSwitch'
import AppIcon from './AppIcon.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { matchingPages, type PageCommand } from './navigation-target'

const open = defineModel<boolean>('open', { default: false })
const activated = ref(open.value)

const router = useRouter()
const sessionStore = useSessionStore()
const { switchSession } = useSessionSwitch()
const query = ref('')

const searchBox = ref<HTMLElement>()
const navigating = ref(false)
let opener: HTMLElement | null = null
let pendingPage: PageCommand | 'tasks' | null = null
const taskMatch = computed(() => ['任务中心', '已收起', '历史记录'].some(label => label.includes(query.value.trim())))
const pageItems = computed(() => matchingPages(
  query.value, sessionStore.selectedSessionId, sessionStore.currentSession?.kind === 'zhixue_import',
))

const sessionItems = computed<SessionSummary[]>(() => {
  const term = query.value.trim().toLowerCase()
  if (!term) return sessionStore.sessions
  return sessionStore.sessions.filter((session) =>
    session.name.toLowerCase().includes(term),
  )
})

const hasResults = computed(() => taskMatch.value || pageItems.value.length + sessionItems.value.length > 0)

function clearSearch() {
  query.value = ''
  searchBox.value?.querySelector('input')?.focus()
}

function openPage(item: PageCommand | 'tasks') {
  if (navigating.value) return
  pendingPage = item
  open.value = false
}

// 等快捷面板释放焦点再切页，否则会关闭目标页刚打开的弹层。
async function onCloseAutoFocus(event: Event) {
  const item = pendingPage
  pendingPage = null
  if (!item) return restoreOverlayFocus(event, opener)
  event.preventDefault()
  if (item === 'tasks') {
    dockPanel.value = 'tasks'
    return
  }
  navigating.value = true
  try {
    const destination = router.resolve(item.path)
    if (router.currentRoute.value.fullPath !== destination.fullPath && await router.push(item.path)) {
      if (opener?.isConnected) opener.focus({ preventScroll: true })
      return
    }
    await nextTick()
    if ((destination.query.tab === 'exports' && sessionStore.currentSession)
      || document.querySelector('[role="dialog"][data-state="open"], [role="alertdialog"]')) return
    const workspace = document.getElementById('main-workspace')
    if (!workspace) return
    const current = (selector: string) => [...workspace.querySelectorAll<HTMLElement>(selector)]
      .find(element => !element.closest('.page-leave-active'))
    const tab = current('.page-header__navigation [aria-current="page"]')
    const target = tab ?? current('h1') ?? workspace
    target.focus({ preventScroll: true })
  } finally {
    navigating.value = false
  }
}

async function chooseSession(session: SessionSummary): Promise<void> {
  if (navigating.value) return
  navigating.value = true
  try {
    if (await switchSession(session.id)) open.value = false
  } finally {
    navigating.value = false
  }
}

function onGlobalKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey
    || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k') return
  event.preventDefault()
  if (event.repeat || navigating.value || pendingPage || confirmRequest.value) return
  if (!open.value && document.querySelector('[role="dialog"][data-state="open"], [role="alertdialog"]')) return
  open.value = !open.value
}

watch(open, (value) => {
  if (!value) return
  activated.value = true
  const active = document.activeElement
  opener = active instanceof HTMLElement && active !== document.body ? active : null
  query.value = ''
}, { flush: 'sync' })

onMounted(() => window.addEventListener('keydown', onGlobalKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onGlobalKeydown))
</script>

<template>
  <DialogRoot v-if="activated" v-model:open="open">
    <DialogPortal>
      <DialogOverlay class="command-palette__overlay fx-overlay" />
      <DialogContent class="command-palette fx-dialog" :aria-describedby="undefined"
        @close-auto-focus="onCloseAutoFocus">
        <VisuallyHidden><DialogTitle>快速跳转</DialogTitle></VisuallyHidden>
        <ListboxRoot class="command-palette__listbox" highlight-on-hover :aria-busy="navigating || undefined">
          <div ref="searchBox" class="command-palette__search app-input-group">
            <Search :size="16" :stroke-width="1.8" aria-hidden="true" />
            <ListboxFilter
              v-model="query"
              auto-focus
              class="command-palette__input"
              placeholder="搜索页面、页签或考试，如“课堂讲评”"
              aria-label="搜索页面或考试"
              role="combobox"
              aria-expanded="true"
              aria-controls="quick-navigation-options"
              aria-autocomplete="list"
            />
            <AppIconButton v-if="query" label="清空搜索" size="compact" icon="close" @click="clearSearch" />
          </div>
          <ListboxContent id="quick-navigation-options" class="command-palette__content" aria-label="跳转结果">
            <ListboxGroup v-if="taskMatch || pageItems.length">
              <ListboxGroupLabel class="command-palette__group-label">页面</ListboxGroupLabel>
              <ListboxItem v-if="taskMatch" class="command-palette__item" value="tasks" text-value="任务中心"
                @select="openPage('tasks')">
                <ListChecks :size="16" aria-hidden="true" />
                <span class="command-palette__item-copy"><strong>任务中心</strong><small>当前、已收起和历史记录</small></span>
              </ListboxItem>
              <ListboxItem
                v-for="item in pageItems"
                :key="item.path"
                class="command-palette__item"
                :value="`page:${item.path}`"
                :text-value="item.label"
                @select="openPage(item)"
              >
                <AppIcon :name="item.icon" :size="16" />
                <span class="command-palette__item-copy">
                  <strong>{{ item.label }}</strong>
                  <small>{{ item.description }}</small>
                </span>
              </ListboxItem>
            </ListboxGroup>
            <ListboxGroup v-if="sessionItems.length">
              <ListboxGroupLabel class="command-palette__group-label">切换考试</ListboxGroupLabel>
              <ListboxItem
                v-for="session in sessionItems"
                :key="session.id"
                class="command-palette__item"
                :value="`session:${session.id}`"
                :text-value="session.name"
                @select="chooseSession(session)"
              >
                <AppIcon name="exam" :size="16" />
                <span class="command-palette__item-copy">
                  <strong>{{ session.name }}</strong>
                  <small>{{ [formatSessionDate(session.created_at), session.kind === 'zhixue_import' ? '导入成绩' : '扫描考试'].filter(Boolean).join(' · ') }}</small>
                </span>
                <em v-if="session.id === sessionStore.selectedSessionId" class="command-palette__current">当前</em>
              </ListboxItem>
            </ListboxGroup>
          </ListboxContent>
          <p v-if="sessionStore.loadState === 'error'" class="command-palette__empty" role="alert">
            考试列表读取失败，可从侧栏重新加载
          </p>
          <p v-else-if="!hasResults" class="command-palette__empty" role="status">
            {{ sessionStore.loadState === 'loading' ? '正在读取考试…' : '没有匹配的页面或考试，试试更短的关键词' }}
          </p>
          <footer class="command-palette__footer">
            <span v-if="hasResults"><kbd>↑</kbd> <kbd>↓</kbd> 选择</span>
            <span v-if="hasResults"><kbd>Enter</kbd> 打开</span>
            <span><kbd>Esc</kbd> 关闭</span>
          </footer>
        </ListboxRoot>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>

<style scoped>
.command-palette__overlay {
  position: fixed;
  inset: 0;
  z-index: var(--layer-command-mask);
  background: var(--color-overlay-mask);
  backdrop-filter: blur(2px);
}

.command-palette {
  position: fixed;
  inset-inline: 0;
  top: 14vh;
  z-index: var(--layer-command);
  width: min(560px, calc(100vw - var(--space-6)));
  margin-inline: auto;
  overflow: hidden;
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-overlay);
  background: var(--color-bg-surface);
  box-shadow: var(--shadow-overlay);
}

.command-palette__listbox {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
}

.command-palette__search {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  border-block-end: var(--border-width) solid var(--color-border-subtle);
  color: var(--color-text-muted);
}

.command-palette__search:focus-within {
  color: var(--color-accent);
}

.command-palette__input {
  min-width: 0;
  min-height: var(--control-height-default);
  flex: 1;
  border: 0;
  background: transparent;
  color: var(--color-text-primary);
  outline: none;
}

.command-palette__content {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  max-height: min(400px, 50vh);
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  padding: var(--space-2);
}

.command-palette__group-label {
  padding: var(--space-2) var(--space-2) var(--space-1);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
}

.command-palette__item {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-control);
  color: var(--color-text-secondary);
  cursor: pointer;
}

.command-palette__item[data-highlighted] {
  background: var(--color-bg-selected);
  color: var(--color-accent);
}

.command-palette__item > svg,
.command-palette__current {
  flex: none;
}

.command-palette__item-copy {
  display: grid;
  min-width: 0;
  gap: 1px;
}

.command-palette__item-copy strong,
.command-palette__item-copy small {
  overflow-wrap: anywhere;
  line-height: var(--line-height-body);
}

.command-palette__item-copy strong {
  color: var(--color-text-primary);
  font-weight: var(--font-weight-medium);
}

.command-palette__item-copy small {
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
}

.command-palette__current {
  margin-inline-start: auto;
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  font-style: normal;
}

.command-palette__empty {
  margin: 0;
  padding: var(--space-6) var(--space-4);
  color: var(--color-text-muted);
  text-align: center;
}

.command-palette__footer {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  padding: var(--space-2) var(--space-4);
  background: var(--color-bg-app);
  border-block-start: var(--border-width) solid var(--color-border-subtle);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
}

.command-palette__footer kbd {
  display: inline-block;
  padding-inline: var(--space-1);
  border-radius: var(--radius-tag);
  border: var(--border-width) solid var(--color-border-default);
  background: var(--color-bg-surface);
  font-family: var(--font-family-mono);
  color: var(--color-text-secondary);
}
</style>
