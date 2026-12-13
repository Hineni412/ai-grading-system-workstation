<script setup lang="ts">
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'

defineProps<{ message: string; retryLabel: string; stale?: boolean }>()
defineEmits<{ retry: [] }>()
</script>

<template>
  <FeedbackBanner class="workbench-source-error" :tone="stale ? 'warning' : 'error'">
    <div class="workbench-notice-body">
      <span>{{ message }}</span>
      <AppButton size="small" :aria-label="retryLabel" @click="$emit('retry')">重试</AppButton>
    </div>
  </FeedbackBanner>
</template>
