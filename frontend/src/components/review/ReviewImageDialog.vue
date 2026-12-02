<script setup lang="ts">
import { ref } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import type { ReviewItemLike } from '../../api/review'
import type { EvidenceSource } from '../../composables/use-evidence-viewer'
import ReviewEvidenceViewer from './ReviewEvidenceViewer.vue'

withDefaults(defineProps<{ item: ReviewItemLike; source?: EvidenceSource; hideCropOutline?: boolean }>(), { source: 'crop' })
const emit = defineEmits<{ close: [] }>()
const open = ref(true)
</script>

<template>
  <AppDialog
    :open="open"
    title="放大查看答卷"
    class="review-image-dialog"
    @update:open="open = $event"
    @close-auto-focus="emit('close')"
  >
    <template #header-extra>
      <strong>{{ item.student_name }} · {{ item.question_id }}</strong>
    </template>
    <ReviewEvidenceViewer
      :item="item"
      :previous-item="null"
      :next-item="null"
      :source="source"
      :expandable="false"
      :hide-crop-outline="hideCropOutline"
    />
  </AppDialog>
</template>
