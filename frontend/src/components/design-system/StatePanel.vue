<script lang="ts">
export type StateKind = 'empty' | 'loading' | 'error'
</script>

<script setup lang="ts">
import { Inbox, LoaderCircle } from '@lucide/vue'

import { cn } from '@/lib/utils'
import FeedbackBanner from './FeedbackBanner.vue'

defineProps<{
  kind: StateKind
  title: string
  description?: string
  detail?: string
  retryLabel?: string
  compact?: boolean
}>()

defineEmits<{
  retry: []
}>()

</script>

<template>
  <FeedbackBanner v-if="kind === 'error'" class="state-panel" data-testid="state-panel"
    data-kind="error" :data-compact="compact || undefined"
    tone="error" :title="title" :description="description" :action-label="retryLabel"
    @action="$emit('retry')">
    <p v-if="detail" class="state-panel__detail text-xs">{{ detail }}</p>
    <slot name="actions" />
  </FeedbackBanner>
  <section
    v-else
    class="state-panel fx-enter min-w-0"
    :class="kind === 'empty'
      ? cn('flex flex-col items-center text-center', compact ? 'p-4' : 'px-6 py-10')
      : cn('grid grid-cols-[var(--space-1)_minmax(0,1fr)] rounded-(--radius-panel) border border-border bg-card',
           compact ? 'gap-2 px-2 py-1' : 'gap-4 p-5')"
    data-testid="state-panel"
    :data-kind="kind"
    :data-compact="compact || undefined"
    role="status"
    :aria-busy="kind === 'loading' ? 'true' : undefined"
  >
    <div v-if="kind === 'loading' && !compact" class="state-panel__marker rounded-(--radius-tag) bg-primary" aria-hidden="true" />
    <Inbox v-if="kind === 'empty' && !compact" class="state-panel__empty-icon" :size="22" aria-hidden="true" />
    <div class="state-panel__content grid min-w-0 gap-2">
      <div class="flex items-center gap-2" :class="kind === 'empty' && 'justify-center'">
        <LoaderCircle
          v-if="kind === 'loading'"
          class="state-panel__icon shrink-0 text-primary motion-safe:animate-spin"
          :class="compact ? 'size-4' : 'size-5'"
          aria-hidden="true"
        />
        <h3
          class="m-0"
          :class="compact ? 'text-(length:--font-size-dense) font-medium text-(--color-text-secondary)' : 'text-base font-semibold'"
        >{{ title }}</h3>
      </div>
      <p v-if="description" class="state-panel__description m-0 text-(--color-text-secondary)">{{ description }}</p>
      <p v-if="detail" class="state-panel__detail m-0 text-xs text-foreground">{{ detail }}</p>
      <div v-if="kind === 'loading' && !compact" class="state-panel__skeletons grid gap-2 py-2" aria-hidden="true">
        <span
          v-for="line in 3"
          :key="line"
          class="state-panel__skeleton block h-3 rounded-(--radius-tag) bg-(--color-bg-selected) last:w-[62%]"
        />
      </div>
      <div v-if="$slots.actions" class="state-panel__actions flex flex-wrap gap-2" :class="{ 'justify-center': kind === 'empty' }">
        <slot name="actions" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.state-panel__empty-icon { box-sizing: content-box; padding: var(--space-2); margin-bottom: var(--space-3); border-radius: var(--radius-overlay); color: var(--color-accent); background: var(--color-accent-subtle); }
.state-panel__description { max-inline-size: 42em; font-size: var(--font-size-dense); line-height: var(--line-height-relaxed); text-wrap: pretty; overflow-wrap: anywhere; }
.state-panel[data-kind='empty'] .state-panel__content { justify-items: center; }
.state-panel__detail { overflow-wrap: anywhere; }
.state-panel[data-kind='loading'][data-compact] {
  display: inline-grid;
  inline-size: fit-content;
  max-inline-size: 100%;
  vertical-align: middle;
  grid-template-columns: minmax(0, 1fr);
  background: transparent;
  border-color: transparent;
}
@media (prefers-reduced-motion: no-preference) {
  .state-panel__skeleton { animation: state-panel-breathe 1.6s ease-in-out infinite alternate; }
  @keyframes state-panel-breathe { to { opacity: .45; } }
}
</style>
