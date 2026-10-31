<script setup lang="ts">
import { computed, ref } from 'vue'

import { Button } from 'tdesign-vue-next'
import { cn } from '@/lib/utils'
import type { AppIconName } from '../../navigation'
import AppIcon from '../shell/AppIcon.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(defineProps<{
  label: string
  icon?: AppIconName
  size?: 'default' | 'small' | 'compact'
  type?: 'button' | 'submit' | 'reset'
  variant?: 'ghost' | 'secondary'
  disabled?: boolean
}>(), {
  type: 'button',
  size: 'default',
  variant: 'ghost',
  disabled: false,
})

const variantMap = {
  ghost: 'text',
  secondary: 'outline',
} as const

const buttonClass = computed(() =>
  cn('app-icon-button flex-none', props.variant === 'secondary' && 'bg-card'),
)

const root = ref<{ $el?: HTMLElement } | null>(null)
defineExpose({
  focus: () => { const el = root.value?.$el ?? root.value; (el as HTMLElement | undefined)?.focus?.() },
})
</script>

<template>
  <Button
    ref="root"
    v-bind="$attrs"
    :variant="variantMap[variant]"
    theme="default"
    shape="square"
    :size="size === 'default' ? 'medium' : 'small'"
    :data-size="size"
    :class="buttonClass"
    :data-variant="variant"
    :type="type"
    :disabled="disabled"
    :aria-label="label"
    :title="typeof $attrs.title === 'string' ? $attrs.title : label"
  >
    <slot><AppIcon v-if="icon" :name="icon" /></slot>
  </Button>
</template>
