<script setup lang="ts" generic="T extends string">
import { moveNavigationFocus } from '../../../lib/navigation-focus'

defineProps<{ label: string; options: readonly { id: T; label: string }[] }>()
const model = defineModel<T>({ required: true })
</script>

<template>
  <div class="app-segmented yz-choices" role="group" :aria-label="label"
    @keydown="moveNavigationFocus($event, 'button')">
    <button v-for="option in options" :key="option.id" type="button"
      :aria-pressed="model === option.id" @click="model = option.id">{{ option.label }}</button>
  </div>
</template>
