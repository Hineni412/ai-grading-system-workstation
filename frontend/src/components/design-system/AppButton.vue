<script setup lang="ts">
import { computed, ref, useAttrs, type Component } from 'vue'
import { BookOpen, ChevronDown, LoaderCircle } from '@lucide/vue'

import Button from 'tdesign-vue-next/es/button'
import { Button as LinkButton } from '@/components/ui/button'
import { cn } from '@/lib/utils'

defineOptions({ inheritAttrs: false })
const emit = defineEmits<{ click: [event: MouseEvent] }>()

const props = withDefaults(defineProps<{
  variant?: 'primary' | 'secondary' | 'ghost' | 'disclosure' | 'preview' | 'danger'
  size?: 'default' | 'small'
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
  loading?: boolean
  loadingLabel?: string
  block?: boolean
  ripple?: boolean
}>(), {
  variant: 'secondary',
  size: 'default',
  type: 'button',
  disabled: false,
  loading: false,
  loadingLabel: '正在处理',
  block: false,
  ripple: false,
})

// 保留存量 RouterLink / as-child 用法；TDesign Button 的 tag 只接受原生标签。
const attrs = useAttrs()
const polymorphic = computed(() => Boolean(attrs.as || attrs.asChild || attrs['as-child']))
const buttonComponent = computed<Component>(() => polymorphic.value ? LinkButton : Button)
const linkVariants = {
  primary: 'default', secondary: 'outline', ghost: 'ghost',
  disclosure: 'ghost', preview: 'outline', danger: 'destructive',
} as const

const variantMap = {
  primary: 'base',
  secondary: 'outline',
  ghost: 'text',
  disclosure: 'text',
  preview: 'outline',
  danger: 'base',
} as const
const theme = computed(() => props.variant === 'danger' ? 'danger' : props.variant === 'primary' ? 'primary' : 'default')

const root = ref<{ $el?: HTMLElement } | null>(null)
defineExpose({
  focus: () => { const el = root.value?.$el ?? root.value; (el as HTMLElement | undefined)?.focus?.() },
})

const buttonClass = computed(() =>
  cn(
    'app-button',
    props.variant === 'secondary' && 'bg-card',
    props.variant === 'ghost' && 'text-primary',
    props.loading && 'is-loading',
    props.block && 'is-block w-full',
    props.ripple && 'relative overflow-hidden',
  ),
)

// 点击涟漪（来源：Inspira UI · Ripple Button 的效果，按需开启，默认关闭）。
// 颜色用 currentColor：跟随按钮文字色，不引入新的颜色令牌。
const RIPPLE_DURATION_MS = 600
const ripples = ref<Array<{ key: number; x: number; y: number; size: number }>>([])
let rippleKey = 0

function handleRippleClick(event: MouseEvent): void {
  if (!props.ripple || props.disabled || props.loading) return
  const button = event.currentTarget as HTMLElement | null
  if (!button) return
  // jsdom 下 getBoundingClientRect 全为 0，涟漪尺寸为 0，不产生可见副作用。
  const rect = button.getBoundingClientRect()
  const size = Math.max(rect.width, rect.height)
  const key = ++rippleKey
  ripples.value.push({
    key,
    x: event.clientX - rect.left - size / 2,
    y: event.clientY - rect.top - size / 2,
    size,
  })
  setTimeout(() => {
    ripples.value = ripples.value.filter((ripple) => ripple.key !== key)
  }, RIPPLE_DURATION_MS)
}

function handleClick(event: MouseEvent): void {
  if (props.disabled || props.loading) {
    event.preventDefault()
    return
  }
  handleRippleClick(event)
  emit('click', event)
}
</script>

<template>
  <component
    :is="buttonComponent"
    ref="root"
    v-bind="$attrs"
    :variant="polymorphic ? linkVariants[variant] : variantMap[variant]"
    :theme="theme"
    :size="polymorphic ? (size === 'small' ? 'sm' : 'default') : (size === 'small' ? 'small' : 'medium')"
    :block="block"
    :class="buttonClass"
    :data-variant="variant"
    :data-size="size"
    :type="type"
    :disabled="disabled || loading"
    :aria-busy="loading || undefined"
    @click="handleClick"
  >
    <span class="app-button__content">
      <span v-if="$slots.leading || variant === 'preview' || variant === 'disclosure'" class="app-button__icon inline-flex items-center" aria-hidden="true">
        <slot name="leading">
          <ChevronDown v-if="variant === 'disclosure'" class="app-button__chevron" :size="14" />
          <BookOpen v-else :size="15" />
        </slot>
      </span>
      <span class="app-button__label inline-flex items-center"><slot /></span>
      <LoaderCircle v-if="loading" class="app-button__spinner motion-safe:animate-spin" :size="16" aria-hidden="true" />
    </span>
    <span v-if="loading" class="app-button__loading-label sr-only">{{ loadingLabel }}</span>
    <span
      v-if="ripple"
      class="app-button__ripples pointer-events-none absolute inset-0"
      aria-hidden="true"
    >
      <span
        v-for="rippleItem in ripples"
        :key="rippleItem.key"
        class="app-button__ripple absolute rounded-full opacity-30"
        :style="{
          width: `${rippleItem.size}px`,
          height: `${rippleItem.size}px`,
          top: `${rippleItem.y}px`,
          left: `${rippleItem.x}px`,
        }"
      />
    </span>
  </component>
</template>

<style scoped>
.app-button__content {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  min-width: 0;
  max-width: 100%;
}

.is-loading :is(.app-button__icon, .app-button__label) { opacity: 0; }
.app-button__spinner { position: absolute; inset: 0; margin: auto; }

.app-button__ripple {
  background: currentcolor;
  transform: scale(0);
  animation: app-button-rippling 600ms ease-out;
}

@keyframes app-button-rippling {
  to {
    transform: scale(2);
    opacity: 0;
  }
}
</style>
