<script setup lang="ts">
import { computed } from 'vue'
import { Badge } from '@/components/ui/badge'
import { paperExamYear, paperKind, type PaperLabelSource } from './paper-labels'

const props = defineProps<{ paper: PaperLabelSource }>()

const examYear = computed(() => paperExamYear(props.paper))
const kind = computed(() => paperKind(props.paper))
</script>

<template>
  <span class="paper-tags">
    <Badge
      v-if="examYear"
      as="span"
      variant="outline"
      class="paper-tag paper-tag--year"
      :title="paper.is_entrance_exam ? paper.exam_year?.reason : undefined"
    >{{ examYear }}</Badge>
    <Badge
      v-else-if="paper.is_entrance_exam"
      as="span"
      variant="outline"
      class="paper-tag paper-tag--year-missing"
      :title="paper.exam_year?.reason"
    >年份待核对</Badge>
    <Badge v-if="kind" as="span" variant="outline" class="paper-tag" :class="`is-${kind.key}`">{{ kind.label }}</Badge>
  </span>
</template>

<style scoped>
.paper-tags { display: inline-flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.paper-tag { padding: 0 5px; border-radius: 4px; font-size: var(--font-size-caption); line-height: 18px; }
.paper-tag--year { color: var(--color-text-secondary); font-variant-numeric: tabular-nums; }
.paper-tag--year-missing { color: var(--color-warning); background: var(--color-warning-subtle); border-color: color-mix(in srgb, var(--color-warning-mark) 40%, transparent); }
.paper-tag.is-entrance { color: var(--color-accent); background: var(--color-accent-subtle); border-color: color-mix(in srgb, var(--color-accent) 35%, transparent); }
.paper-tag.is-midterm { color: var(--color-info); background: var(--color-info-subtle); border-color: color-mix(in srgb, var(--color-info) 35%, transparent); }
.paper-tag.is-final { color: var(--color-ai); background: var(--color-ai-subtle); border-color: color-mix(in srgb, var(--color-ai) 35%, transparent); }
.paper-tag.is-quiz, .paper-tag.is-mock, .paper-tag.is-other { color: var(--color-text-secondary); background: var(--color-bg-subtle); }
</style>
