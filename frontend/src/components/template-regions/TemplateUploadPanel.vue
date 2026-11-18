<script setup lang="ts">
import { computed, ref } from 'vue'
import { useObjectUrl } from '@vueuse/core'
import { Radio as TRadio, RadioGroup as TRadioGroup } from 'tdesign-vue-next'

import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import type { PageRole, TemplateSummary, UploadPageRole } from '../../api/template-regions'
import type { TemplateUploadState } from '../../stores/template-regions'

const props = withDefaults(defineProps<{
  template: TemplateSummary | null
  status: TemplateUploadState
  errorMessage?: string
  assignmentStatus?: 'idle' | 'saving' | 'error'
  draftSyncPending?: boolean
  assignmentNeedsRetry?: boolean
  snapshotPending?: boolean
}>(), { assignmentStatus: 'idle' })
const emit = defineEmits<{
  upload: [file: File, firstPageRole: UploadPageRole]
  choose: []
  assign: []
}>()
const file = ref<File | null>(null)
const firstPageRole = ref<PageRole>()
const uploading = computed(() => props.status === 'uploading')
const manualAssignment = computed(() => props.status === 'needs-page-role' || firstPageRole.value !== undefined)
const previewUrl = useObjectUrl(computed(() => manualAssignment.value ? file.value : null))
const canUpload = computed(() => file.value !== null && !uploading.value
  && (!manualAssignment.value || firstPageRole.value !== undefined)
  && props.assignmentStatus !== 'saving' && !props.assignmentNeedsRetry && !props.snapshotPending)
const currentSecondPageRole = computed<PageRole>(() =>
  props.template?.first_page_role === 'back' ? 'front' : 'back',
)
const currentAssignmentCopy = computed(() => {
  const first = props.template?.first_page_role === 'back' ? '反面' : '正面'
  const second = currentSecondPageRole.value === 'front' ? '正面' : '反面'
  return `PDF 第 1 页 → ${first}；第 2 页 → ${second}`
})
const assignmentLabel = computed(() => {
  if (props.assignmentStatus === 'saving') return '正在处理页序…'
  if (props.draftSyncPending) return '继续同步草稿'
  return props.assignmentNeedsRetry ? '继续核对页序' : '交换当前正反面'
})

function choose(event: Event): void {
  file.value = (event.target as HTMLInputElement).files?.[0] ?? null
  firstPageRole.value = undefined
  emit('choose')
}
function submit(): void {
  if (file.value && canUpload.value) emit('upload', file.value, firstPageRole.value ?? 'auto')
}
</script>

<template>
  <section
    class="template-upload"
    :class="{ 'template-upload--has-current': template }"
    aria-labelledby="template-upload-title"
  >
    <div v-if="template" class="template-upload__current">
      <div class="template-upload__current-copy">
        <h2 id="template-upload-title">当前页序</h2>
        <strong>{{ currentAssignmentCopy }}</strong>
      </div>
      <AppButton
        type="button" variant="secondary" size="small"
        data-action="swap-current-pages"
        :aria-label="assignmentNeedsRetry ? assignmentLabel : '交换当前正反面。题框坐标保持不变，已确认题框会回到待确认状态'"
        :disabled="assignmentStatus === 'saving' || uploading || snapshotPending"
        @click="emit('assign')"
      >
        {{ assignmentLabel }}
      </AppButton>
      <slot name="actions" />
    </div>
    <div v-else class="template-upload__intro">
      <h2 id="template-upload-title">上传双页样卷</h2>
      <p>系统会在本机判断 PDF 前两页的正反面。</p>
    </div>
    <component :is="template ? 'details' : 'div'" :class="template ? 'template-upload__replacement' : 'template-upload__entry'">
      <summary v-if="template">
        <span>样卷信息 / 更换样卷</span>
      </summary>
      <div :class="{ 'template-upload__replacement-panel': template }">
        <div v-if="template" class="template-upload__source-summary">
          <div class="template-upload__thumbs" aria-label="当前样卷预览">
            <figure v-for="page in (['front', 'back'] as const)" :key="page">
              <img :src="template.pages[page].url" :alt="page === 'front' ? '当前样卷正面' : '当前样卷反面'" loading="lazy" decoding="async">
              <figcaption>{{ page === 'front' ? '正面' : '反面' }}</figcaption>
            </figure>
          </div>
          <p>交换页序会把已确认题框恢复为待确认。</p>
        </div>
        <form class="template-upload__form" @submit.prevent="submit">
          <label class="template-upload__file">
            <span>{{ template ? '新样卷 PDF' : '样卷 PDF' }}</span>
            <input type="file" accept="application/pdf,.pdf" :disabled="uploading" @change="choose">
          </label>
          <FeedbackBanner v-if="manualAssignment && file" tone="warning" class="template-upload__page-role">
            <div class="template-upload__page-role-heading">
              <strong>请核对 PDF 第 1 页</strong>
              <a v-if="previewUrl" :href="previewUrl" target="_blank" rel="noopener">打开所选 PDF</a>
            </div>
            <fieldset :disabled="uploading">
              <legend>请选择第 1 页的正反面</legend>
              <TRadioGroup v-model="firstPageRole" class="template-upload__role-options" aria-label="PDF 第 1 页">
                <TRadio value="front">正面</TRadio>
                <TRadio value="back">反面</TRadio>
              </TRadioGroup>
            </fieldset>
          </FeedbackBanner>
          <AppButton type="submit" :disabled="!canUpload" :loading="uploading" loading-label="正在读取样卷"
            variant="primary">
            {{ uploading ? '正在读取样卷…' : manualAssignment ? '确认页序并上传' : template ? '确认更换样卷' : '上传并打开画框' }}
          </AppButton>
        </form>
      </div>
    </component>
    <FeedbackBanner v-if="errorMessage" tone="error" :description="errorMessage" class="template-upload__error" />
  </section>
</template>
