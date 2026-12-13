<script setup lang="ts">
import { getCurrentInstance, h, nextTick, onBeforeUnmount, onMounted, ref, render, watch } from 'vue'
import { type SelectProps } from 'tdesign-vue-next'
import Select from '../design-system/AppSelect.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { X, ZoomIn, ZoomOut } from '@lucide/vue'
import { syncSelectInput } from '../../lib/utils'

// @ts-expect-error The established editor is a framework-neutral JavaScript module.
import answerRegionEditor from '../../../../components/answer_region_editor/editor.js'
import editorMarkup from '../../../../components/answer_region_editor/editor.html?raw'

export interface EditorRegion {
  region_uuid: string
  page: 'front' | 'back'
  region_order: number
  x: number
  y: number
  w: number
  h: number
  mapped_question_id: string | null
  mapping_status: string
  is_confirmed?: boolean
  multi_region_confirmed?: boolean
}

export interface EditorState {
  revision: number
  active_page?: 'front' | 'back'
  regions: EditorRegion[]
  undo_stack?: EditorRegion[][]
  redo_stack?: EditorRegion[][]
  drawer_open?: boolean
}

export interface EditorIssue {
  code: string
  message: string
  region_uuid?: string | null
  question_id?: string | null
}

const props = defineProps<{
  modelValue: EditorState
  images: Record<'front' | 'back', { url: string; width: number; height: number }>
  manualQuestionOptions: Array<{ value: string; label: string }>
  automaticCandidates: string[]
  issues: EditorIssue[]
  readOnly?: boolean
  saveStatus?: string
  finishDisabled?: boolean
  activePage?: 'front' | 'back'
  singlePage?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: EditorState]
  finish: [value: { revision: number }]
  exit: [value: { revision: number }]
}>()

const host = ref<HTMLElement | null>(null)
let dispose: (() => void) | undefined
const owner = getCurrentInstance()
const controlsContext = owner?.appContext ?? null
let editorPage: 'front' | 'back' = 'front'
let requestedPage: 'front' | 'back' | undefined

function syncControls(event?: Event): void {
  const root = host.value
  if (!root) return
  root.querySelectorAll<HTMLElement>('[data-page], [data-action="create"]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.classList.contains('is-active')))
  })
  const toggle = root.querySelector<HTMLButtonElement>('[data-action="drawer"]')
  const drawer = root.querySelector<HTMLElement>('[data-role="drawer"]')
  if (!toggle || !drawer) return
  const wasOpen = toggle.getAttribute('aria-expanded')
  toggle.setAttribute('aria-expanded', String(!drawer.hidden))
  if (wasOpen === 'true' && drawer.hidden) toggle.focus({ preventScroll: true })
  if (wasOpen === 'false' && !drawer.hidden) {
    drawer.querySelector<HTMLElement>('[data-action="drawer-close"]')?.focus({ preventScroll: true })
  }
  // 定位、删除会替换整行。继续定位相同或相邻的题框，避免焦点退回页面开头。
  const button = event?.target instanceof Element ? event.target.closest('button') : null
  if (button && !button.isConnected && button.dataset.regionUuid && !drawer.hidden) {
    const id = button.dataset.regionUuid
    const index = props.modelValue.regions.findIndex(region => region.region_uuid === id)
    const targets = Array.from(drawer.querySelectorAll<HTMLButtonElement>('[data-action="locate"]'))
    const next = targets.find(target => target.dataset.regionUuid === id)
      ?? targets[Math.min(index, targets.length - 1)] ?? drawer.querySelector<HTMLElement>('[data-action="drawer-close"]')
    next?.focus({ preventScroll: true })
    next?.scrollIntoView({ block: 'nearest' })
  }
  const empty = drawer.querySelector<HTMLElement>('.drawer-empty')
  if (empty) empty.textContent = props.readOnly ? '暂无题框。' : '点击「连续框选」，在样卷上拖动鼠标画出题框。'
}

function handleControlKey(event: KeyboardEvent): void {
  if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return
  const button = event.target instanceof Element ? event.target.closest('button') : null
  if (!button) return
  // 空格在画布上用于平移，在按钮上保留原生激活行为。
  if (event.code === 'Space') event.stopPropagation()
  if (!button.dataset.page || props.singlePage) return
  const keys = ['Home', 'End', 'ArrowLeft', 'ArrowRight']
  if (!keys.includes(event.key)) return
  event.preventDefault()
  event.stopPropagation()
  const page = event.key === 'Home' ? 'front' : event.key === 'End' ? 'back'
    : button.dataset.page === 'front' ? 'back' : 'front'
  const next = host.value?.querySelector<HTMLButtonElement>(`[data-page="${page}"]`)
  if (next && next !== button && !next.disabled) {
    next.focus({ preventScroll: true })
    next.click()
  }
}

function initialize(): void {
  if (!host.value) return
  const current = host.value.querySelector<HTMLElement>('[data-page].is-active')?.dataset.page
  const drawer = host.value.querySelector<HTMLElement>('[data-role="drawer"]')
  const drawerOpen = dispose && drawer ? !drawer.hidden : props.modelValue.drawer_open
  const continuousDrawing = !props.readOnly && host.value.querySelector('[data-role="editor-root"]')
    ?.classList.contains('is-create-mode')
  editorPage = requestedPage ?? (current === 'front' || current === 'back' ? current : undefined)
    ?? props.activePage ?? props.modelValue.active_page ?? 'front'
  requestedPage = undefined
  dispose?.()
  dispose = answerRegionEditor({
    parentElement: host.value,
    data: {
      editor_state: { ...props.modelValue, active_page: editorPage, drawer_open: drawerOpen },
      continuous_drawing: continuousDrawing,
      images: props.images,
      image_sizes: {
        front: [props.images.front.width, props.images.front.height],
        back: [props.images.back.width, props.images.back.height],
      },
      manual_question_options: props.manualQuestionOptions,
      automatic_candidates: props.automaticCandidates,
      validation_issues: props.issues,
      read_only: props.readOnly,
      save_status: props.saveStatus,
      finish_disabled: props.finishDisabled,
    },
    renderMappingSelect(element: HTMLElement, { 'aria-label': label, ...selectProps }: SelectProps & { 'aria-label': string }) {
      const vnode = h(Select, {
        ...selectProps, class: 'app-select',
        onPopupVisibleChange: (open: boolean) => { element.toggleAttribute('data-open', open) },
        onKeydown: (event: KeyboardEvent) => {
          if (event.key === 'Escape' && element.hasAttribute('data-open')) event.stopPropagation()
        },
      })
      vnode.appContext = controlsContext
      render(vnode, element)
      syncSelectInput(element, { 'aria-label': label })
      return () => render(null, element)
    },
    renderIconButton(element: HTMLElement, { action, label }: { action: 'zoom-in' | 'zoom-out' | 'drawer-close'; label: string }) {
      const icons = { 'zoom-in': ZoomIn, 'zoom-out': ZoomOut, 'drawer-close': X }
      const vnode = h(AppIconButton, { label, size: 'small', 'data-action': action },
        { default: () => h(icons[action], { size: 16, 'aria-hidden': true }) })
      vnode.appContext = controlsContext
      render(vnode, element)
      return () => render(null, element)
    },
    setStateValue(name: string, value: EditorState) {
      if (name === 'editor_state') {
        editorPage = value.active_page ?? editorPage
        syncControls()
        emit('update:modelValue', value)
      }
    },
    setTriggerValue(name: string, value: { revision: number }) {
      if (name === 'finish_requested') emit('finish', value)
      if (name === 'exit_requested') emit('exit', value)
    },
  })
  if (props.singlePage) {
    host.value.querySelectorAll<HTMLElement>('[data-page]').forEach(node => { node.hidden = true })
  }
  syncControls()
}

let initializeQueued = false
function scheduleInitialize(): void {
  if (initializeQueued) return
  initializeQueued = true
  void nextTick(() => {
    initializeQueued = false
    if (host.value) initialize()
  })
}

onMounted(initialize)
watch(
  () => [props.images, props.manualQuestionOptions, props.automaticCandidates, props.issues,
    props.readOnly, props.finishDisabled],
  scheduleInitialize,
  { deep: true },
)
watch(() => props.activePage, page => {
  // A page emitted by this editor is an acknowledgement, not an external switch.
  if (page === undefined || page === editorPage) return
  requestedPage = page
  scheduleInitialize()
})
watch(
  () => [props.saveStatus, props.modelValue.revision],
  ([status, revision]) => {
    const output = host.value?.querySelector<HTMLElement>('[data-role="status-save"]')
    if (output) output.textContent = `${status || '草稿'} · 修订 ${revision}`
  },
)
onBeforeUnmount(() => dispose?.())
</script>

<template>
  <div ref="host" class="template-region-editor" v-html="editorMarkup"
    @click="syncControls" @keydown.capture="handleControlKey" @keydown.esc="syncControls"></div>
</template>
