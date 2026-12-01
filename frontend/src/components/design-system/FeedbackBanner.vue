<script lang="ts">
export type FeedbackTone = 'info' | 'success' | 'warning' | 'error'
</script>

<script setup lang="ts">
import AppIconButton from './AppIconButton.vue'
import { computed } from 'vue'

import { cn } from '@/lib/utils'
import AppButton from './AppButton.vue'

defineOptions({ inheritAttrs: false })

const props = defineProps<{
  tone: FeedbackTone
  title?: string
  description?: string
  actionLabel?: string
  actionVariant?: 'secondary' | 'disclosure' | 'danger'
  actionExpanded?: boolean
  dismissible?: boolean
}>()

defineEmits<{
  action: []
  dismiss: []
}>()

const hasActions = computed(() => Boolean(props.actionLabel || props.dismissible))
const bannerClass = computed(() =>
  cn(
    'feedback-banner app-notice fx-enter grid grid-cols-[var(--space-1)_minmax(0,1fr)] items-start gap-3 rounded-(--radius-panel) border border-border bg-(--app-notice-tint) text-foreground',
    hasActions.value && 'sm:grid-cols-[var(--space-1)_minmax(0,1fr)_auto]',
    props.title ? 'p-4' : 'px-3 py-2',
  ),
)

const computedRole = computed(() =>
  props.tone === 'warning' || props.tone === 'error' ? 'alert' : 'status',
)

</script>

<template>
  <aside
    v-bind="$attrs"
    :class="bannerClass"
    data-testid="feedback-banner"
    :data-tone="tone"
    :role="($attrs.role as string | undefined) ?? computedRole"
  >
    <div
      class="feedback-banner__marker self-stretch rounded-(--radius-tag) bg-(--app-notice-ink)"
      aria-hidden="true"
    />
    <div class="feedback-banner__copy grid min-w-0 gap-1">
      <strong v-if="title" class="font-semibold">{{ title }}</strong>
      <p v-if="description" class="m-0" :class="title ? 'text-(--color-text-secondary)' : undefined">{{ description }}</p>
      <slot />
    </div>
    <div v-if="hasActions" class="feedback-banner__actions flex flex-wrap gap-2 max-sm:col-start-2">
      <AppButton v-if="actionLabel" type="button" size="small"
        :variant="actionVariant === 'danger' ? 'ghost' : (actionVariant ?? 'secondary')"
        :class="{ 'is-danger': actionVariant === 'danger' }"
        :aria-expanded="actionVariant === 'disclosure' ? actionExpanded : undefined"
        @click="$emit('action')">
        {{ actionLabel }}
      </AppButton>
      <AppIconButton v-if="dismissible" label="关闭提示" @click="$emit('dismiss')" icon="close" />
    </div>
  </aside>
</template>
