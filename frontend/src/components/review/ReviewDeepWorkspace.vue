<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { SplitterGroup, SplitterPanel, SplitterResizeHandle } from 'reka-ui'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { formatClassName } from '../../utils/class-label'

import {
  resolveReviewItem,
  type ReviewMediaLinks,
  type ReviewItemLike,
} from '../../api/review'
import type { EvidenceSource } from '../../composables/use-evidence-viewer'
import type { ReviewTarget } from '../../stores/review-drafts'
import type { ScanStudentMatchOption } from '../../api/scan-grading'
import AppIcon from '../shell/AppIcon.vue'
import AppButton from '../design-system/AppButton.vue'
import BackButton from '../design-system/BackButton.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'
import ReviewEvidenceViewer from './ReviewEvidenceViewer.vue'
import { provideStepFocus } from '../results-center/step-focus'
import ReviewImageDialog from './ReviewImageDialog.vue'
import ReviewScoringInspector from './ReviewScoringInspector.vue'

interface StudentNav {
  previousName: string | null
  nextName: string | null
  position: string | null
}

const props = defineProps<{
  item: ReviewItemLike
  previousItem: ReviewItemLike | null
  nextItem: ReviewItemLike | null
  backLabel?: string
  sessionId: number | null
  questionId: string | null
  studentNav: StudentNav | null
  studentOptions?: ScanStudentMatchOption[]
  activeStudentId?: number | null
  studentSearchNotice?: string
  answerPanelOpen?: boolean
  switching?: boolean
  stayAfterConfirm?: boolean
  refreshingSavedScore?: boolean
}>()

const imageExpanded = ref(false)

const sourceOptions: readonly {
  value: EvidenceSource
  label: string
  mediaKey: keyof ReviewMediaLinks
}[] = [
  { value: 'crop', label: '裁剪证据', mediaKey: 'crop_url' },
  { value: 'original_front', label: '原卷正面', mediaKey: 'original_front_url' },
  { value: 'original_back', label: '原卷反面', mediaKey: 'original_back_url' },
]
const selectedSource = ref<EvidenceSource>('crop')
const resolvedItem = computed(() => resolveReviewItem(props.item))
provideStepFocus(() => resolvedItem.value.review_item_id)
const availableSources = computed(() =>
  sourceOptions.filter((option) => Boolean(resolvedItem.value.media[option.mediaKey])),
)

function selectSource(source: EvidenceSource): void {
  selectedSource.value = source
}

watch(
  () => resolvedItem.value.review_item_id,
  () => {
    selectedSource.value = availableSources.value[0]?.value ?? 'crop'
  },
  { immediate: true, flush: 'sync' },
)

const emit = defineEmits<{
  back: []
  'student-nav': [direction: -1 | 1]
  'student-pick': [studentId: number | undefined]
  'toggle-answer-panel': []
  confirmed: [target: ReviewTarget, isCurrent: () => boolean]
}>()

// 保存分数后题框数据作废：下一次查看重新读取成绩中心数据。
const marksVersion = ref(0)

function onConfirmed(target: ReviewTarget, isCurrent: () => boolean): void {
  if (!isCurrent() || props.sessionId !== target.sessionId) return
  marksVersion.value += 1
  emit('confirmed', target, isCurrent)
}
</script>

<template>
  <section
    class="review-deep-workspace"
    :class="{ 'review-deep-workspace--switching': switching === true }"
    data-testid="review-deep-workspace"
    aria-labelledby="review-deep-title"
  >
    <header class="review-deep-workspace__header">
      <BackButton data-testid="back-to-batch" :label="backLabel || `${item.question_id} 批量复核`" @click="emit('back')" />
      <div class="review-deep-workspace__identity">
        <h2 id="review-deep-title">{{ item.student_name }}</h2>
        <span>{{ [item.student_code, formatClassName(item.class_name)].filter(Boolean).join(' · ') }}</span>
      </div>
      <div
        v-if="studentNav"
        class="review-deep-workspace__student-nav"
        role="group"
        aria-label="切换学生"
      >
        <AppButton
          type="button"
          :disabled="studentNav.previousName === null"
          :title="studentNav.previousName
            ? `上一名：${studentNav.previousName}（快捷键 ↑）`
            : '已是第一个学生'"
          :aria-label="studentNav.previousName
            ? `上一名学生：${studentNav.previousName}`
            : '上一名学生（已是第一个）'"
          variant="secondary" size="small" @click="emit('student-nav', -1)"
        >
          <ChevronLeft :size="15" aria-hidden="true" /> 上一名
        </AppButton>
        <span v-if="studentNav.position" class="review-deep-workspace__position">
          {{ studentNav.position }}
        </span>
        <AppButton
          type="button"
          :disabled="studentNav.nextName === null"
          :title="studentNav.nextName
            ? `下一名：${studentNav.nextName}（快捷键 ↓）`
            : '已是最后一个学生'"
          :aria-label="studentNav.nextName
            ? `下一名学生：${studentNav.nextName}`
            : '下一名学生（已是最后一个）'"
          variant="secondary" size="small" @click="emit('student-nav', 1)"
        >
          下一名 <ChevronRight :size="15" aria-hidden="true" />
        </AppButton>
      </div>
      <div class="review-deep-workspace__tools">
        <div v-if="studentOptions?.length" class="review-deep-workspace__student-search">
          <AppIcon name="search" :size="14" class="review-deep-workspace__search-icon" />
          <StudentMatchSelect
            :model-value="activeStudentId ?? undefined"
            :students="studentOptions"
            placeholder="姓名、学号或拼音"
            aria-label="搜索并跳转到学生"
            @update:model-value="emit('student-pick', $event)"
          />
          <span v-if="studentSearchNotice" class="review-deep-workspace__search-notice" role="status">
            {{ studentSearchNotice }}
          </span>
        </div>
        <AppButton
          size="small"
          class="review-deep-workspace__panel-toggle"
          :aria-expanded="answerPanelOpen === true"
          aria-haspopup="dialog"
          title="显示或隐藏原题与参考答案"
          @click="emit('toggle-answer-panel')"
        >
          <template #leading><AppIcon name="book-open" :size="15" /></template>
          题目与答案
        </AppButton>
      </div>
    </header>

    <slot name="strip" />

    <SplitterGroup
      class="review-deep-workspace__body"
      direction="horizontal"
      :keyboard-resize-by="5"
    >
      <SplitterPanel class="review-deep-workspace__evidence" :default-size="64" :min-size="30">
        <ReviewEvidenceViewer
          :item="item"
          :previous-item="previousItem"
          :next-item="nextItem"
          :source="selectedSource"
          :marks-version="marksVersion"
          @expand="imageExpanded = true"
        >
          <template #leading>
            <div
              v-if="resolvedItem.media.originals_available !== false"
              class="review-deep-workspace__sources"
              role="group"
              aria-label="证据来源"
            >
              <button
                v-for="option in availableSources"
                :key="option.value"
                type="button"
                :aria-pressed="selectedSource === option.value"
                @click="selectSource(option.value)"
              >
                {{ option.label }}
              </button>
            </div>
          </template>
        </ReviewEvidenceViewer>
      </SplitterPanel>
      <SplitterResizeHandle
        class="review-deep-workspace__divider"
        aria-label="调整答卷区宽度"
        aria-orientation="vertical"
        title="拖动或按左右方向键调整宽度"
      />
      <SplitterPanel class="review-deep-workspace__scoring" size-unit="px" :min-size="380">
        <ReviewScoringInspector
          :stay-after-confirm="stayAfterConfirm === true"
          :refreshing-saved-score="refreshingSavedScore === true"
          @confirmed="onConfirmed"
        />
      </SplitterPanel>
    </SplitterGroup>
    <ReviewImageDialog v-if="imageExpanded" :item="item" :source="selectedSource" @close="imageExpanded = false" />
  </section>
</template>
