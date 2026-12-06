<script setup lang="ts">
import { Check, ShoppingBasket } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'

withDefaults(defineProps<{
  pressed?: boolean | null
  label?: string
  title?: string
  size?: 'default' | 'small' | 'compact'
  variant?: 'ghost' | 'secondary' | 'primary'
}>(), {
  pressed: null,
  label: '加入试卷篮',
})
</script>

<template>
  <AppIconButton
    class="question-basket-button"
    :label="label"
    :title="title || (pressed && label === '加入试卷篮' ? '移出试卷篮' : label)"
    :aria-pressed="pressed ?? undefined"
    :icon="pressed ? Check : ShoppingBasket"
    :size="size"
    :variant="variant"
  />
</template>

<style scoped>
.question-basket-button.app-icon-button[aria-pressed='true'] {
  color: var(--color-accent);
  background: var(--color-accent-subtle);
}
</style>
