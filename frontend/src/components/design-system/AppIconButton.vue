<script setup lang="ts">
import { computed, ref, type Component } from 'vue'

import Button from 'tdesign-vue-next/es/button'
import { clsx } from 'clsx'
import type { AppIconName } from '../../navigation'
import AppIcon from '../shell/AppIcon.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(defineProps<{
  label: string
  caption?: string
  icon?: AppIconName | Component
  size?: 'default' | 'small' | 'compact'
  type?: 'button' | 'submit' | 'reset'
  variant?: 'ghost' | 'secondary' | 'primary'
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
  primary: 'base',
} as const
const iconSizes = { default: 18, small: 16, compact: 15 } as const

const buttonClass = computed(() =>
  clsx('app-icon-button flex-none', props.variant === 'secondary' && 'bg-card'),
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
    :theme="variant === 'primary' ? 'primary' : 'default'"
    :shape="caption ? 'rectangle' : 'square'"
    :size="size === 'default' ? 'medium' : 'small'"
    :data-size="size"
    :data-caption="caption ? '' : undefined"
    :class="buttonClass"
    :data-variant="variant"
    :type="type"
    :disabled="disabled"
    :aria-label="label"
    :title="typeof $attrs.title === 'string' ? $attrs.title : label"
  >
    <slot>
      <AppIcon v-if="typeof icon === 'string'" :name="icon" />
      <component :is="icon" v-else-if="icon" :size="iconSizes[size]" aria-hidden="true" />
    </slot>
    <span v-if="caption" class="app-icon-button__caption">{{ caption }}</span>
  </Button>
</template>
