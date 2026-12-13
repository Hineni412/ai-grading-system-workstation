<script lang="ts">
export type StateKind = 'empty' | 'loading' | 'error'
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { Inbox, LoaderCircle, TriangleAlert, type LucideIcon } from '@lucide/vue'

import { cn } from '@/lib/utils'
import AppButton from './AppButton.vue'

const props = defineProps<{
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

/* 颜色走 tokens.css 令牌（经 Tailwind 任意值引用） */
const markerClasses: Record<StateKind, string> = {
  empty: 'bg-(--color-info)',
  loading: 'bg-primary',
  error: 'bg-destructive',
}

const kindIcons: Record<StateKind, LucideIcon> = {
  empty: Inbox,
  loading: LoaderCircle,
  error: TriangleAlert,
}

const iconClasses: Record<StateKind, string> = {
  empty: 'text-(--color-info)',
  loading: 'text-primary',
  error: 'text-destructive',
}

const markerClass = computed(() =>
  cn('state-panel__marker rounded-(--radius-tag)', markerClasses[props.kind]),
)
</script>

<template>
  <section
    class="state-panel fx-enter min-w-0"
    :class="kind === 'empty'
      ? cn('flex flex-col items-center text-center', compact ? 'p-4' : 'px-6 py-10')
      : cn('grid grid-cols-[var(--space-1)_minmax(0,1fr)] rounded-(--radius-panel) border border-border bg-card',
           compact ? 'gap-2 px-3 py-2' : 'gap-4 p-5', kind === 'error' && 'app-notice')"
    data-testid="state-panel"
    :data-kind="kind"
    :data-compact="compact || undefined"
    :role="kind === 'error' ? 'alert' : 'status'"
    :aria-busy="kind === 'loading' ? 'true' : undefined"
  >
    <div v-if="kind !== 'empty'" :class="markerClass" aria-hidden="true" />
    <Inbox v-if="kind === 'empty' && !compact" class="state-panel__empty-icon" :size="22" aria-hidden="true" />
    <div class="state-panel__content grid min-w-0 gap-2">
      <div class="flex items-center gap-2" :class="kind === 'empty' && 'justify-center'">
        <component
          v-if="kind !== 'empty'"
          :is="kindIcons[kind]"
          :class="cn('state-panel__icon shrink-0', compact ? 'size-4' : 'size-5', iconClasses[kind], kind === 'loading' && 'motion-safe:animate-spin')"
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
      <AppButton
        v-if="kind === 'error' && retryLabel"
        class="state-panel__action justify-self-start"
        :size="compact ? 'small' : 'default'"
        variant="secondary"
        type="button"
        @click="$emit('retry')"
      >
        {{ retryLabel }}
      </AppButton>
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
  grid-template-columns: minmax(0, 1fr);
  background: transparent;
  border-color: transparent;
}
.state-panel[data-kind='loading'][data-compact] .state-panel__marker { display: none; }
@media (prefers-reduced-motion: no-preference) {
  .state-panel__skeleton { animation: state-panel-breathe 1.6s ease-in-out infinite alternate; }
  @keyframes state-panel-breathe { to { opacity: .45; } }
}
</style>
