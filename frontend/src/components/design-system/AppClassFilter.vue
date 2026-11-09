<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'
import AppSelect from './AppSelect.vue'
import { vSelectInput } from '../../lib/utils'
import { formatClassName, sortClassNames } from '../../utils/class-label'

const props = withDefaults(defineProps<{
  modelValue: string | null
  classes: readonly string[]
  allValue?: string | null
  disabled?: boolean
  ariaLabel?: string
}>(), { allValue: null, disabled: false, ariaLabel: '班级' })
const emit = defineEmits<{
  'update:modelValue': [value: string | null]
  change: [value: string | null]
}>()
const root = ref<HTMLElement | null>(null)
const caption = ref<HTMLElement | null>(null)
const measurement = ref<HTMLElement | null>(null)
const cramped = ref(false)
const names = computed(() => sortClassNames(props.classes).filter(name => name !== props.allValue))
const options = computed(() => [{ value: false as const, label: '全部' },
  ...names.value.map(value => ({ value, label: formatClassName(value) }))])
const value = computed(() => props.modelValue === props.allValue ? false : props.modelValue ?? false)
const many = computed(() => names.value.length > 4)
const dropdown = computed(() => many.value || cramped.value)
const activeIndex = computed(() => Math.max(0, options.value.findIndex(option => option.value === value.value)))
let keyboardSelection: string | false | undefined
let focusFrame = 0
watch(value, selected => {
  if (keyboardSelection !== selected) return
  keyboardSelection = undefined
  // 班级写入路由后页壳会聚焦标题；键盘切班后仍留在当前选项。
  focusFrame = requestAnimationFrame(() => {
    root.value?.querySelector<HTMLButtonElement>('button[aria-checked="true"]')?.focus({ preventScroll: true })
  })
}, { flush: 'post' })
onBeforeUnmount(() => cancelAnimationFrame(focusFrame))

function measureFit() {
  if (!root.value || !caption.value || !measurement.value) { cramped.value = false; return }
  const gap = parseFloat(getComputedStyle(root.value).columnGap) || 0
  const available = root.value.clientWidth - caption.value.offsetWidth - gap
  cramped.value = measurement.value.offsetWidth > available + 1
}
useResizeObserver([root, caption, measurement], measureFit)
watch(options, () => { void nextTick(measureFit) }, { flush: 'post' })

function choose(option: unknown) {
  if (props.disabled || (option !== false && typeof option !== 'string')) return
  const selected = option === false ? props.allValue : option
  if (selected === props.modelValue) return
  emit('update:modelValue', selected)
  emit('change', selected)
}
function navigate(event: KeyboardEvent, index: number) {
  if (props.disabled || event.altKey || event.ctrlKey || event.metaKey) return
  const key = event.key
  if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(key)) return
  event.preventDefault()
  const length = options.value.length
  const next = key === 'Home' ? 0 : key === 'End' ? length - 1
    : (index + (key === 'ArrowLeft' || key === 'ArrowUp' ? -1 : 1) + length) % length
  const target = event.currentTarget as HTMLButtonElement
  target.parentElement?.querySelectorAll<HTMLButtonElement>('button')[next]?.focus()
  keyboardSelection = options.value[next]?.value
  choose(keyboardSelection)
}
</script>

<template>
  <div ref="root" class="app-class-filter" :class="{ 'app-class-filter--many': many }">
    <span ref="caption" class="app-class-filter__label">班级</span>
    <!-- 测量内容同时保留分段的自然宽度，切成下拉后仍可随空间恢复。 -->
    <span v-if="!many" class="app-class-filter__sizer" aria-hidden="true" inert>
      <span ref="measurement" class="app-segmented">
        <span v-for="(option, index) in options" :key="index" :class="{ 'is-active': value === option.value }">{{ option.label }}</span>
      </span>
    </span>
    <AppSelect v-if="dropdown" v-select-input class="app-class-filter__select" :value="value"
      :options="options" :disabled="disabled" :aria-label="ariaLabel" @change="choose" />
    <div v-else class="app-segmented app-class-filter__segments" role="radiogroup" :aria-label="ariaLabel">
      <button v-for="(option, index) in options" :key="index" type="button" role="radio"
        :aria-checked="value === option.value" :tabindex="index === activeIndex ? 0 : -1" :disabled="disabled"
        @click="choose(option.value)" @keydown="navigate($event, index)">{{ option.label }}</button>
    </div>
  </div>
</template>

<style scoped>
.app-class-filter {
  display: inline-grid;
  grid-template-columns: max-content minmax(0, 1fr);
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  max-width: 100%;
  font-size: var(--font-size-dense);
}
.app-class-filter__label { color: var(--color-text-secondary); white-space: nowrap; }
.app-class-filter__sizer { grid-area: 1 / 2; height: 0; overflow: hidden; visibility: hidden; pointer-events: none; }
.app-class-filter__sizer > span { width: max-content; }
.app-class-filter__select, .app-class-filter__segments { grid-area: 1 / 2; min-width: 0; }
.app-class-filter--many { width: 220px; }
.app-class-filter__select { --app-control-height: var(--control-height-small); --app-control-font-size: var(--font-size-dense); width: 100%; }
.app-class-filter__segments > button:hover:not(:disabled) { color: var(--color-accent); }
.app-class-filter__segments > button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
</style>
