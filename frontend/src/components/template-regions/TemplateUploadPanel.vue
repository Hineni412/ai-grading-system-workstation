<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { useObjectUrl } from '@vueuse/core'
import { ArrowLeftRight, FileUp, Settings2 } from '@lucide/vue'
import { Radio as TRadio, RadioGroup as TRadioGroup } from 'tdesign-vue-next'

import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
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
const fileInput = ref<HTMLInputElement | null>(null)
const settingsTrigger = ref<InstanceType<typeof AppButton> | null>(null)
const settingsOpen = ref(false)
const fileNameId = useId()
const pageOrderNoteId = useId()
const firstPageRole = ref<PageRole>()
const uploading = computed(() => props.status === 'uploading')
const assignmentSaving = computed(() => props.assignmentStatus === 'saving')
const canChangeTemplate = computed(() => !assignmentSaving.value && !uploading.value && !props.snapshotPending)
const manualAssignment = computed(() => props.status === 'needs-page-role' || firstPageRole.value !== undefined)
const previewUrl = useObjectUrl(computed(() => manualAssignment.value ? file.value : null))
const canUpload = computed(() => file.value !== null && canChangeTemplate.value && !props.assignmentNeedsRetry
  && (!manualAssignment.value || firstPageRole.value !== undefined))
const currentSecondPageRole = computed<PageRole>(() =>
  props.template?.first_page_role === 'back' ? 'front' : 'back',
)
const currentAssignmentCopy = computed(() => {
  const first = props.template?.first_page_role === 'back' ? '反面' : '正面'
  const second = currentSecondPageRole.value === 'front' ? '正面' : '反面'
  return `PDF 第 1 页 → ${first}；第 2 页 → ${second}`
})
const assignmentLabel = computed(() => {
  if (assignmentSaving.value) return '正在处理页序…'
  if (props.draftSyncPending) return '继续同步草稿'
  return props.assignmentNeedsRetry ? '继续核对页序' : '交换正反面'
})

function choose(event: Event): void {
  const input = event.target as HTMLInputElement
  const selected = input.files?.[0]
  if (!selected) return
  file.value = selected
  input.value = ''
  firstPageRole.value = undefined
  emit('choose')
}

function assignCurrentPages(): void {
  settingsOpen.value = false
  emit('assign')
}

function restoreSettingsFocus(event: Event): void {
  event.preventDefault()
  settingsTrigger.value?.$el.focus({ preventScroll: true })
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
        v-if="assignmentSaving || assignmentNeedsRetry"
        type="button" variant="secondary" size="small"
        :disabled="!canChangeTemplate"
        @click="emit('assign')"
      >
        {{ assignmentLabel }}
      </AppButton>
      <slot name="actions" />
    </div>
    <div v-if="template" class="template-upload__settings">
      <span v-if="uploading || status === 'needs-page-role'" role="status" class="template-upload__hint">
        {{ uploading ? '正在读取新样卷…' : '请核对新样卷的页序' }}
      </span>
      <AppButton ref="settingsTrigger" type="button" variant="secondary" size="small"
        aria-haspopup="dialog" @click="settingsOpen = true">
        <template #leading><Settings2 :size="15" /></template>
        样卷设置
      </AppButton>
    </div>
    <div v-else class="template-upload__intro">
      <h2 id="template-upload-title">上传双页样卷</h2>
      <p>系统会在本机判断 PDF 前两页的正反面。</p>
    </div>
    <component
      :is="template ? AppDialog : 'div'"
      v-bind="template ? { open: settingsOpen, title: '样卷设置' } : {}"
      @update:open="settingsOpen = $event"
      @close-auto-focus="restoreSettingsFocus"
    >
      <div v-if="template" class="template-upload__preview">
        <h3 class="template-upload__section-title">当前样卷</h3>
        <div class="template-upload__previews">
          <figure v-for="page in (['front', 'back'] as const)" :key="page">
            <figcaption>
              <strong>{{ page === 'front' ? '正面' : '反面' }}</strong>
              <span>PDF 第 {{ page === template.first_page_role ? 1 : 2 }} 页</span>
            </figcaption>
            <img :src="template.pages[page].url" :alt="page === 'front' ? '当前样卷正面' : '当前样卷反面'" decoding="async">
          </figure>
        </div>
        <div class="template-upload__page-order">
          <p v-if="!assignmentNeedsRetry" :id="pageOrderNoteId" class="template-upload__hint">
            {{ template.is_confirmed ? '交换后需重新确认题框，已完成的预检将失效。' : '交换后，题框随原页换面。' }}
          </p>
          <AppButton type="button" variant="secondary" size="small" data-action="swap-current-pages"
            :aria-describedby="assignmentNeedsRetry ? undefined : pageOrderNoteId"
            :disabled="!canChangeTemplate" @click="assignCurrentPages">
            <template #leading><ArrowLeftRight :size="15" /></template>
            {{ assignmentLabel }}
          </AppButton>
        </div>
      </div>
      <div :class="{ 'template-upload__replace': template }">
        <template v-if="template">
          <h3 class="template-upload__section-title">更换样卷</h3>
          <p class="template-upload__hint">请选双页 PDF。若继续使用旧草稿，需重新核对题框位置。</p>
        </template>
        <form class="template-upload__form" @submit.prevent="submit">
          <div class="template-upload__file">
            <input ref="fileInput" type="file" accept="application/pdf,.pdf" hidden :disabled="uploading" @change="choose">
            <AppButton type="button" variant="secondary" :disabled="uploading"
              :aria-describedby="file ? fileNameId : undefined" @click="fileInput?.click()">
              <template #leading><FileUp :size="15" /></template>
              {{ file ? '重新选择 PDF' : '选择 PDF' }}
            </AppButton>
            <span v-if="file" :id="fileNameId" class="template-upload__file-name">{{ file.name }}</span>
          </div>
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
          <FeedbackBanner v-if="errorMessage" tone="error" :description="errorMessage" class="template-upload__error" />
          <AppButton type="submit" :disabled="!canUpload" :loading="uploading" loading-label="正在读取样卷"
            variant="primary">
            {{ uploading ? '正在读取样卷…' : manualAssignment ? '确认页序并上传' : template ? '确认更换样卷' : '上传并打开画框' }}
          </AppButton>
        </form>
      </div>
    </component>
    <FeedbackBanner v-if="template && errorMessage" tone="error"
      :description="errorMessage" class="template-upload__error" />
  </section>
</template>
