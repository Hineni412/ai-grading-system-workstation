<script setup lang="ts">
import { ref, watch } from 'vue'

// 保留输入中的小数点。文本框不响应滚轮步进，只有完整的数字才交给上层。
const props = defineProps<{ modelValue: number | null; invalidDraft?: string }>()
const emit = defineEmits<{
  'update:modelValue': [value: number | null, raw: string]
}>()
const draft = ref<string | null>(props.invalidDraft ?? null)

function parse(raw: string): number | null {
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(raw.trim())) return null
  const value = Number(raw)
  return Number.isFinite(value) ? value : null
}

function input(event: Event) {
  const field = event.target as HTMLInputElement
  if (event instanceof InputEvent && event.isComposing) return
  if (field.value === draft.value) return
  draft.value = field.value
  emit('update:modelValue', parse(field.value), field.value)
}

function finish() {
  if (draft.value !== null && parse(draft.value) !== null) draft.value = null
}

watch([() => props.modelValue, () => props.invalidDraft], ([value, invalidDraft]) => {
  if (invalidDraft !== undefined) {
    draft.value = invalidDraft
    return
  }
  if (draft.value !== null && parse(draft.value) !== value) draft.value = null
})
</script>

<template>
  <input class="app-input" type="text" inputmode="decimal" autocomplete="off"
    :value="draft ?? modelValue ?? ''" @input="input" @compositionend="input" @change="input" @blur="finish">
</template>
