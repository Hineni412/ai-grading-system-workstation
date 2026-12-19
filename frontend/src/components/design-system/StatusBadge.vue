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

const toneTokens: Record<StatusTone, { color: string; background: string; mark?: string }> = {
  neutral: { color: '--color-text-secondary', background: '--color-bg-subtle' },
  info: { color: '--color-info-ink', background: '--color-info-subtle', mark: '--color-info' },
  success: { color: '--color-success-ink', background: '--color-success-subtle', mark: '--color-success' },
  warning: { color: '--color-warning', background: '--color-warning-subtle', mark: '--color-warning-mark' },
  danger: { color: '--color-danger-ink', background: '--color-danger-subtle', mark: '--color-danger' },
  ai: { color: '--color-ai', background: '--color-ai-subtle' },
  teacher: { color: '--color-teacher', background: '--color-teacher-subtle', mark: '--color-success' },
}
// 行内引用语义令牌，避免组件库主题优先级改变原有状态含义。
const badgeStyle = computed(() => {
  const { color, background, mark } = toneTokens[props.tone]
  return {
    color: `var(${color})`,
    background: `var(${background})`,
    borderColor: `color-mix(in srgb, var(${color}) 17%, transparent)`,
    '--status-mark': `var(${mark ?? color})`,
  }
})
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
