<script setup lang="ts">
import { ref } from 'vue'
import { saveConfigScanReview, type ConfigQuestionPreview, type ConfigSource } from '../../api/config-workspace'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import { sourceQuestionAssetUrl } from './config-question-materials'

const props = defineProps<{ source: ConfigSource; question: ConfigQuestionPreview }>()
const emit = defineEmits<{ close: []; saved: [source: ConfigSource, questionId: string] }>()
const initialDraft = props.question.scan_review?.draft ?? ''
const draft = ref(initialDraft)
const editor = ref<HTMLTextAreaElement | null>(null)
const imageFailed = ref(false)
const saving = ref(false)
const error = ref('')

function resetDraft(): void {
  draft.value = initialDraft
  error.value = ''
  editor.value?.focus()
}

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
    @open-auto-focus.prevent="editor?.focus({ preventScroll: true })"
    @update:open="open => { if (!open && !saving) emit('close') }"
  >
    <ul v-if="question.scan_review?.issues.length" class="app-notice scan-review__issues">
      <li v-for="issue in question.scan_review.issues" :key="issue">{{ issue }}</li>
    </ul>
    <form id="config-scan-question-review" class="scan-review__pair" @submit.prevent="save">
      <div>
        <h3>原图</h3>
        <FeedbackBanner v-if="imageFailed" tone="warning" description="题面裁图暂时无法读取。"
          action-label="重试读取裁图" @action="imageFailed = false" />
        <a v-else :href="sourceQuestionAssetUrl(source, question.question_id, 'question')" target="_blank" rel="noopener">
          <img
            :src="sourceQuestionAssetUrl(source, question.question_id, 'question')"
            alt="原卷这一题的裁图，点击放大"
            @error="imageFailed = true"
          >
        </a>
      </div>
      <div>
        <label for="config-scan-review-draft">识别稿</label>
        <textarea
          id="config-scan-review-draft"
          ref="editor"
          v-model="draft"
          class="app-input"
          rows="12"
          maxlength="24000"
          :disabled="saving"
          :aria-invalid="!draft.trim()"
          :aria-describedby="draft.trim() ? 'config-scan-review-help' : 'config-scan-review-empty config-scan-review-help'"
        />
        <p v-if="!draft.trim()" id="config-scan-review-empty" role="status">请填写题面后再保存。</p>
        <p id="config-scan-review-help">用 $ 包住公式，例如 $x+y=3$。表格每行用 | 分隔单元格。如果某处被误认成配图，删除对应的 [[图1]] 等标记，再补录该处内容。</p>
        <FeedbackBanner v-if="error" tone="error" :description="error" />
      </div>
    </form>
    <template #footer>
      <AppButton v-if="draft !== initialDraft" variant="ghost" class="scan-review__reset"
        :disabled="saving" @click="resetDraft">还原识别稿</AppButton>
      <AppButton variant="secondary" :disabled="saving" @click="emit('close')">取消</AppButton>
      <AppButton
        type="submit"
        form="config-scan-question-review"
        variant="primary"
        loading-label="正在保存题面"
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
  gap: var(--space-4);
  overflow-wrap: anywhere;
}
.scan-review__pair h3,
.scan-review__pair label { display: block; margin: 0 0 var(--space-2); font-weight: var(--font-weight-semibold); }
.scan-review__pair p { margin-block: var(--space-2); color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.scan-review__reset { margin-inline-end: auto; }
.scan-review__pair img { display: block; width: 100%; height: auto; }
.scan-review__pair textarea { width: 100%; resize: vertical; }
.scan-review__issues { padding-inline-start: var(--space-6); margin-block-end: var(--space-3); overflow-wrap: anywhere; }
@media (max-width: 700px) {
  .scan-review__pair { grid-template-columns: minmax(0, 1fr); }
}
</style>
