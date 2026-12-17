<script lang="ts">
export type StatusTone =
  | 'neutral'
  | 'info'
  | 'success'
  | 'warning'
  | 'danger'
  | 'ai'
  | 'teacher'
</script>

<script setup lang="ts">
import Tag from 'tdesign-vue-next/es/tag'
import { computed } from 'vue'

const props = defineProps<{
  tone: StatusTone
  label: string
}>()

const toneTokens: Record<StatusTone, { color: string; background: string }> = {
  neutral: { color: '--color-text-secondary', background: '--color-bg-subtle' },
  info: { color: '--color-info', background: '--color-info-subtle' },
  success: { color: '--color-success', background: '--color-success-subtle' },
  warning: { color: '--color-warning', background: '--color-warning-subtle' },
  danger: { color: '--color-danger', background: '--color-danger-subtle' },
  ai: { color: '--color-ai', background: '--color-ai-subtle' },
  teacher: { color: '--color-teacher', background: '--color-teacher-subtle' },
}
// 行内引用语义令牌，避免组件库主题优先级改变原有状态含义。
const badgeStyle = computed(() => ({
  color: `var(${toneTokens[props.tone].color})`,
  background: `var(${toneTokens[props.tone].background})`,
  borderColor: `color-mix(in srgb, var(${toneTokens[props.tone].color}) 20%, transparent)`,
}))
</script>

<template>
  <Tag
    variant="light-outline"
    class="status-badge max-w-full whitespace-normal wrap-anywhere"
    :style="badgeStyle"
    data-testid="status-badge"
    :data-tone="tone"
    :aria-label="`状态：${label}`"
  >
    {{ label }}
  </Tag>
</template>
