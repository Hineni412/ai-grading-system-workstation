<script lang="ts">
let popupSequence = 0
</script>

<script setup lang="ts">
import { Select, type PopupProps, type SelectProps } from 'tdesign-vue-next'
import { normalizeClass, ref, useAttrs } from 'vue'
import { attachControlPopup, controlPopupProps } from '../../lib/utils'

defineOptions({ inheritAttrs: false })
const props = defineProps<{ popupProps?: PopupProps; multiple?: boolean }>()
type PopupContext = Parameters<NonNullable<SelectProps['onPopupVisibleChange']>>[1]
type ChangeArgs = Parameters<NonNullable<SelectProps['onChange']>>
const emit = defineEmits<{
  change: [value: ChangeArgs[0], context: ChangeArgs[1]]
  keydown: [event: KeyboardEvent]
  'popup-visible-change': [visible: boolean, context: PopupContext]
}>()
const attrs = useAttrs()
const select = ref<{ focus: () => void; blur: () => void } | null>(null)
// 题框映射通过独立 render 根挂载；用模块序号保证各根之间也不重名。
const popupClass = 'app-select-popup-' + popupSequence++
const popupOpen = ref(false)

function popupChanged(visible: boolean, context: PopupContext): void {
  popupOpen.value = visible
  emit('popup-visible-change', visible, context)
}
function keydown(event: KeyboardEvent): void {
  const controlledVisible = attrs.popupVisible ?? attrs['popup-visible']
  const visible = controlledVisible === undefined ? popupOpen.value : controlledVisible !== false && controlledVisible !== null
  const confirming = event.key === 'Enter' && !event.isComposing && visible
  // TDesign 1.20.10 的 Input 单独发送 Enter，选择器的方向键处理器收不到该键。
  // 多选的 TagInput 会先阻止表单提交，但同样没有确认高亮选项。
  // 点击本实例的高亮选项，复用原来的值、禁用判断和 change 事件。
  if (confirming && (props.multiple || !event.defaultPrevented)) {
    const popup = document.getElementsByClassName(popupClass)[0]
    const option = popup?.querySelector<HTMLElement>('.t-select-option__hover, .t-select-option--hover')
    if (option && !option.matches('.t-is-disabled, [aria-disabled="true"]') && option.getClientRects().length) {
      event.preventDefault()
      option.click()
    }
  }
  emit('keydown', event)
  if (confirming) event.preventDefault()
}
defineExpose({ focus: () => select.value?.focus(), blur: () => select.value?.blur() })
</script>

<template>
  <Select ref="select" v-bind="attrs" class="app-select" :multiple="multiple"
    :popup-props="{ ...popupProps, ...controlPopupProps, attach: popupProps?.attach ?? attachControlPopup, overlayClassName: normalizeClass([popupClass, popupProps?.overlayClassName]) }"
    @change="(value, context) => emit('change', value, context)"
    @popup-visible-change="popupChanged" @keydown="keydown">
    <template v-for="(_, name) in $slots" #[name]="slotProps">
      <slot :name="name" v-bind="slotProps ?? {}" />
    </template>
  </Select>
</template>
