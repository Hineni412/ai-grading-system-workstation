<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { Ellipsis, Files } from '@lucide/vue'
import { Card } from 'tdesign-vue-next'
import { computed, nextTick, ref, useId, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { isEntranceQuestion, knowledgeLeafLabel, questionTypeWithSubtype, teachingProgressSourceLabels, type QuestionBankListItem } from '../../api/question-bank'
import { useConfirm } from '../../composables/useConfirm'
import { curriculumVolumeAbbrev } from '../../lib/curriculum-label'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'
import QuestionAnnotationPanel from './QuestionAnnotationPanel.vue'
import QuestionInsights from './QuestionInsights.vue'
import ExamReferenceBadge from './ExamReferenceBadge.vue'
import { useQuestionCardActions } from './useQuestionCardActions'

const props = defineProps<{
  question: QuestionBankListItem
  paperMode?: boolean
  badgeLabel?: string
  compact?: boolean
}>()
const emit = defineEmits<{ similar: [question: QuestionBankListItem] }>()
const bank = useQuestionBankStore()
const { isInBasket, toggleBasket, loadAnswer } = useQuestionCardActions()
const { confirm } = useConfirm()
const detailToggle = ref<InstanceType<typeof AppButton> | null>(null)
const detailArea = ref<HTMLElement | null>(null)
const detailsId = `qb-annotation-${useId()}`
const expanded = computed(() => !props.compact && bank.selectedQuestionId === props.question.id)
const inBasket = computed(() => isInBasket(props.question.id))
const entrance = computed(() => isEntranceQuestion(props.question.exam_reference))
const progressBadge = computed(() => {
  const progress = (bank.detail?.id === props.question.id ? bank.detail.teaching_progress : undefined)
    ?? props.question.teaching_progress
  if (!progress?.source || progress.released) return ''
  const volume = curriculumVolumeAbbrev(progress.effective_min_volume_label)
  const label = progress.source === 'teacher' ? `最低适用 ${volume}` : `含超纲解法（建议≥${volume}）`
  return `${label} · ${teachingProgressSourceLabels[progress.source]}`
})
const knowledgePoints = computed(() => props.question.labels
  ? props.question.labels.knowledge_points
  : props.question.tags
    .filter(tag => tag.tag_type === 'knowledge_point')
    .map(tag => ({ key: tag.tag_value, label: knowledgeLeafLabel(tag.tag_value) }))
    .filter(point => !point.label.startsWith('sk_') && !/_t\d{2}$/.test(point.label)))
function typeLabel(label: string): string {
  return knowledgeLeafLabel(label).replace(/^题型[·：:]\s*/, '')
}
const previews = computed(() => bank.detail?.id === props.question.id ? bank.detail.previews.filter(item => item.url) : [])

function closeDetails() {
  void bank.selectQuestion(null)
}

function scrollDetailIntoView(target: Element | null | undefined) {
  target?.scrollIntoView({
    block: 'nearest', inline: 'nearest',
    behavior: preferredScrollBehavior(),
  })
}

async function toggleDetails() {
  if (expanded.value) {
    closeDetails()
    return
  }
  const trigger: HTMLElement | undefined = detailToggle.value?.$el
  trigger?.focus({ preventScroll: true })
  await bank.selectQuestion(props.question.id)
  await nextTick()
  if (!expanded.value || document.activeElement !== trigger) return
  const target = detailArea.value?.querySelector('.qb-insight-detail h4, .qb-tagpanel .qb-section-heading') ?? detailArea.value
  scrollDetailIntoView(target)
}
async function remove() {
  const id = props.question.id
  if (await confirm({
    title: `把第 ${props.question.question_number || props.question.id} 题移出当前题库？`,
    message: '删除后可立即恢复。',
    confirmLabel: '移出',
    danger: true,
  }) && bank.detail?.id === id) await bank.deleteCurrent()
}
watch(expanded, async (value, wasExpanded) => {
  if (value || !wasExpanded) return
  await nextTick()
  if (bank.selectedQuestionId !== null) return
  const trigger: HTMLElement | undefined = detailToggle.value?.$el
  scrollDetailIntoView(trigger)
  trigger?.focus({ preventScroll: true })
})
</script>

<template>
  <Card :id="`qb-question-${question.id}`" role="article" size="small" :body-style="{ padding: '0' }" class="qb-question-card qb-inline-card" :class="{ 'is-expanded': expanded, 'is-current': expanded, 'is-in-basket': inBasket, 'is-entrance': entrance }">
    <header v-if="!compact || entrance" class="qb-inline-card__heading">
      <h3 class="qb-inline-card__title" tabindex="-1">
        <span v-if="entrance" class="qb-inline-card__entrance">中考真题</span>
        <strong v-if="!compact">第 {{ question.question_number || question.id }} 题</strong>
        <span v-if="!compact && !paperMode" class="qb-inline-card__source" :title="question.paper_title || undefined">{{ question.paper_title || '未命名试卷' }}</span>
        <span v-if="!compact && !paperMode && question.labels?.primary_type" class="qb-dim-tag is-main" :title="`主题型：${question.labels.primary_type.label}`">{{ typeLabel(question.labels.primary_type.label) }}</span>
      </h3>
      <span v-if="!compact && badgeLabel" class="qb-badge-label">{{ badgeLabel }}</span>
      <div v-if="!compact" class="qb-inline-card__heading-actions">
        <TCheckbox class="qb-inline-card__select" :aria-label="`选择第 ${question.question_number || question.id} 题`" :checked="bank.selectedQuestionIds.includes(question.id)" :disabled="bank.selectionIsFull && !bank.selectedQuestionIds.includes(question.id)" @change="checked => bank.toggleQuestionSelection(question.id, checked)">选入</TCheckbox>
        <AppIconButton label="相似题" :icon="Files" size="small" aria-haspopup="dialog" @click="emit('similar', question)" />
        <QuestionBasketButton variant="secondary" size="small" :pressed="inBasket" @click="toggleBasket(question.id)" />
        <div class="qb-inline-card__more">
          <details v-if="expanded && bank.detail?.id === question.id" class="qb-card-menu fx-disclosure-popover">
            <summary class="app-icon-button" data-variant="ghost" data-size="small" aria-label="题目更多操作"><Ellipsis :size="16" aria-hidden="true" /></summary>
            <div>
              <a v-for="preview in previews" :key="preview.preview_type" :href="preview.url!" target="_blank" rel="noopener">{{ preview.preview_type === 'question' ? '打开原卷' : '打开答案原卷' }}<template v-if="preview.page_number"> · 第 {{ preview.page_number }} 页</template></a>
              <button type="button" @click="remove">移出题库</button>
            </div>
          </details>
        </div>
      </div>
    </header>
    <ExamReferenceBadge compact :assessment="question.exam_reference" />
    <div class="qb-inline-card__body">
      <div class="qb-inline-card__stem"><QuestionContentRenderer :blocks="question.rich_content?.question_blocks" :fallback="question.question_text" image-alt="题目配图" /></div>
      <div class="qb-inline-card__summary">
        <div class="qb-inline-card__tags">
          <span class="qb-dim-tag is-form">{{ questionTypeWithSubtype(question.question_type, question.tags) }}</span>
          <span class="qb-dim-tag is-diff">难度 {{ question.difficulty || '待定' }}</span>
          <span v-if="progressBadge" class="qb-dim-tag is-chapter">{{ progressBadge }}</span>
          <span v-if="paperMode && question.labels?.primary_type" class="qb-dim-tag is-main" :title="`主题型：${question.labels.primary_type.label}`">{{ typeLabel(question.labels.primary_type.label) }}</span>
          <span v-for="type in question.labels?.secondary_types ?? []" :key="type.key" class="qb-dim-tag is-sub" :title="`次题型：${type.label}`">{{ typeLabel(type.label) }}</span>
          <span v-for="point in knowledgePoints.slice(0, 2)" :key="point.key" class="qb-dim-tag is-kp" :title="point.label">{{ knowledgeLeafLabel(point.label) }}</span>
          <span v-if="knowledgePoints.length > 2" class="qb-dim-tag is-kp" :title="`另有 ${knowledgePoints.length - 2} 个知识点`">+{{ knowledgePoints.length - 2 }}</span>
        </div>
      </div>
      <QuestionInsights :question="question" />
      <details v-if="question.duplicate_members?.length" class="qb-duplicate-members"><summary>另有 {{ question.duplicate_members.length }} 道相同题</summary><p v-for="member in question.duplicate_members" :key="member.id"><AppButton :to="{ path: '/question-bank', query: { tab: 'paper', paper: member.paper_id, question: member.id } }" variant="ghost" size="small" :as="RouterLink">第 {{ member.question_number }} 题 · {{ member.paper_title }}</AppButton></p></details>
      <div v-if="!compact" class="qb-inline-card__detail-bar">
        <AppButton
          ref="detailToggle"
          type="button"
          variant="disclosure"
          size="small"
          :aria-expanded="expanded"
          :aria-controls="detailsId"
          :aria-label="`${expanded ? '收起详情' : '展开详情'} · 第 ${question.question_number || question.id} 题`"
          @click="toggleDetails"
        >
          {{ expanded ? '收起详情' : '展开详情' }}
        </AppButton>
        <QuestionAnswerPreview
          :key="question.id"
          :title="`第 ${question.question_number || question.id} 题`"
          :load-question="signal => loadAnswer(question.id, signal)"
        />
        <small>判定点 {{ question.evidence_point_count ?? '待核对' }}<template v-if="question.criteria_needs_review"> · 判定点待审核</template></small>
      </div>
      <div v-if="!compact" :id="detailsId" ref="detailArea">
        <Transition name="fx-disclosure">
          <div v-if="expanded" class="qb-inline-card__details">
            <QuestionAnnotationPanel :question="question" inline-details />
            <div v-if="bank.detail?.id === question.id" class="qb-inline-card__detail-end">
              <AppButton type="button" variant="disclosure" size="small" :aria-expanded="true" :aria-controls="detailsId" @click="closeDetails">收起详情</AppButton>
            </div>
          </div>
        </Transition>
      </div>
    </div>
  </Card>
</template>

<style scoped>
.qb-inline-card__entrance {
  flex: none;
  color: var(--color-accent-active);
  font-weight: var(--font-weight-semibold);
  white-space: nowrap;
}
.qb-inline-card__entrance + strong {
  border-inline-start: 1px solid var(--color-border-default);
  padding-inline-start: var(--space-2);
}
.qb-inline-card__title .is-main { max-inline-size: 55%; overflow: hidden; text-overflow: ellipsis; }
</style>
