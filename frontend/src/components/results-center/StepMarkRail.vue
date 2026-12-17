<script setup lang="ts">
import { useStepFocus } from './step-focus'

defineProps<{ blanks?: string[] }>()
const { rail } = useStepFocus()
</script>

<template>
  <div class="mark-rail">
    <span v-for="text in blanks" :key="text" class="mark-rail__blank">{{ text }}</span>
    <div ref="rail" class="mark-rail__tags" />
  </div>
</template>

<style scoped>
.mark-rail:not(:has(.mark-rail__blank, .mark-rail__tags > *)) { display: none; }
.mark-rail, .mark-rail__tags { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; min-width: 0; }
.mark-rail__tags:empty { display: none; }
.mark-rail { padding: 5px 0; }
.mark-rail__blank {
  padding: 4px 10px;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-dense);
  font-weight: 600;
}
</style>
