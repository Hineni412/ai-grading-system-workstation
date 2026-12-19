<script setup lang="ts">
import { Check, ShoppingBasket } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { useAssemblyStore } from '../../stores/assembly'

const assembly = useAssemblyStore()

withDefaults(defineProps<{
  pressed?: boolean | null
  disabled?: boolean
  label?: string
  caption?: string
  title?: string
  size?: 'default' | 'small' | 'compact'
  variant?: 'ghost' | 'secondary' | 'primary'
}>(), {
  pressed: null,
  label: '加入组卷篮',
  variant: 'secondary',
})
</script>

<template>
  <AppIconButton
    class="question-basket-button"
    :caption="caption"
    :disabled="disabled || assembly.loadState === 'loading' || assembly.loadState === 'error'"
    :label="pressed && label === '加入组卷篮' ? '移出组卷篮' : label"
    :title="title || (pressed && label === '加入组卷篮' ? '移出组卷篮' : label)"
    :aria-pressed="pressed ?? undefined"
    :icon="pressed ? Check : ShoppingBasket"
    :size="size"
    :variant="variant"
  />
</template>

<style scoped>
.question-basket-button.app-icon-button[data-variant][aria-pressed='true'] {
  color: var(--color-accent);
  border-color: var(--color-accent);
  background: var(--color-accent-subtle);
}
</style>
