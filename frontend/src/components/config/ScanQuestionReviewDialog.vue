<script setup lang="ts">
import { ref } from 'vue'
import { saveConfigScanReview, type ConfigQuestionPreview, type ConfigSource } from '../../api/config-workspace'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { sourceQuestionAssetUrl } from './config-question-materials'

const props = defineProps<{ source: ConfigSource; question: ConfigQuestionPreview }>()
const emit = defineEmits<{ close: []; saved: [source: ConfigSource, questionId: string] }>()
const draft = ref(props.question.scan_review?.draft ?? '')
const saving = ref(false)
const error = ref('')

async function save(): Promise<void> {
  if (saving.value || !draft.value.trim()) return
  saving.value = true
  error.value = ''
  try {
    const source = await saveConfigScanReview(props.source, props.question.question_id, draft.value)
    emit('saved', source, props.question.question_id)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '题面暂未保存，请重试。'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <AppDialog
    :open="true"
    :title="`核对并修改第 ${question.question_id.replace(/^Q/i, '')} 题`"
    width="wide"
    :dismissible="!saving"
    :close-on-outside="false"
    @update:open="open => { if (!open && !saving) emit('close') }"
  >
    <ul v-if="question.scan_review?.issues.length" class="app-notice scan-review__issues">
      <li v-for="issue in question.scan_review.issues" :key="issue">{{ issue }}</li>
    </ul>
    <form id="config-scan-question-review" class="scan-review__pair" @submit.prevent="save">
      <div>
        <h3>原图</h3>
        <a :href="sourceQuestionAssetUrl(source, question.question_id, 'question')" target="_blank" rel="noopener">
          <img
            :src="sourceQuestionAssetUrl(source, question.question_id, 'question')"
            alt="原卷这一题的裁图，点击放大"
          >
        </a>
      </div>
      <div>
        <label for="config-scan-review-draft">识别稿</label>
        <textarea
          id="config-scan-review-draft"
          v-model="draft"
          class="app-input"
          rows="12"
          maxlength="24000"
          :disabled="saving"
          :aria-invalid="!!error"
          aria-describedby="config-scan-review-help"
        />
        <p id="config-scan-review-help">用 $ 包住公式，例如 $x+y=3$。表格每行用 | 分隔单元格。如果某处被误认成配图，删除对应的 [[图1]] 等标记，再补录该处内容。</p>
        <p v-if="error" role="alert">{{ error }}</p>
      </div>
    </form>
    <template #footer>
      <AppButton variant="secondary" :disabled="saving" @click="emit('close')">取消</AppButton>
      <AppButton
        type="submit"
        form="config-scan-question-review"
        :loading="saving"
        :disabled="saving || !draft.trim()"
      >保存题面</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.scan-review__pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1rem;
}
.scan-review__pair h3,
.scan-review__pair label { display: block; margin: 0 0 .5rem; font-weight: 600; }
.scan-review__pair img { display: block; width: 100%; height: auto; }
.scan-review__pair textarea { width: 100%; resize: vertical; }
.scan-review__issues { padding-inline-start: 1.75rem; }
@media (max-width: 700px) {
  .scan-review__pair { grid-template-columns: minmax(0, 1fr); }
}
</style>
