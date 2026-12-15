<script lang="ts">
export type FeedbackTone = 'info' | 'success' | 'warning' | 'error'
</script>

<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, CircleCheck, Info, TriangleAlert } from '@lucide/vue'

import AppButton from './AppButton.vue'
import AppIconButton from './AppIconButton.vue'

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

const icons = { info: Info, success: CircleCheck, warning: TriangleAlert, error: CircleAlert }

const computedRole = computed(() =>
  props.tone === 'warning' || props.tone === 'error' ? 'alert' : 'status',
)

</script>

<template>
  <aside
    class="feedback-banner app-notice fx-enter"
    data-testid="feedback-banner"
    v-bind="$attrs"
    :data-tone="tone"
    :role="($attrs.role as string | undefined) ?? computedRole"
  >
    <component :is="icons[tone]" class="feedback-banner__icon" :size="16" aria-hidden="true" />
    <div class="feedback-banner__body">
      <div v-if="title || description" class="feedback-banner__copy">
        <strong v-if="title">{{ title }}</strong>
        <span v-if="description">{{ description }}</span>
      </div>
      <slot />
      <AppButton v-if="actionLabel" type="button" size="small"
        :variant="actionVariant === 'danger' ? 'ghost' : (actionVariant ?? 'secondary')"
        :class="{ 'is-danger': actionVariant === 'danger' }"
        :aria-expanded="actionVariant === 'disclosure' ? actionExpanded : undefined"
        @click="$emit('action')">
        {{ actionLabel }}
      </AppButton>
    </div>
    <AppIconButton v-if="dismissible" size="compact" label="关闭提示" @click="$emit('dismiss')" icon="close" />
  </aside>
</template>

<style scoped>
.feedback-banner {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  gap: var(--space-2);
  padding: var(--space-1) var(--space-2);
  border-radius: var(--radius-control);
  color: var(--color-text-primary);
  background: var(--app-notice-tint);
  font-size: var(--font-size-dense);
  line-height: var(--line-height-body);
  text-align: start;
}
.feedback-banner:has(.app-button) { padding-block: 2px; }
.feedback-banner__icon { flex: none; color: var(--app-notice-ink); }
.feedback-banner__body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  min-inline-size: 0;
  gap: var(--space-1) var(--space-2);
}
.feedback-banner__copy,
.feedback-banner__body > :slotted(*) { min-inline-size: 0; max-inline-size: 100%; }
.feedback-banner__copy strong { font-weight: var(--font-weight-semibold); }
.feedback-banner__copy strong + span { margin-inline-start: var(--space-2); }
.feedback-banner__body > :slotted(p) { margin-block: 0; }
</style>
