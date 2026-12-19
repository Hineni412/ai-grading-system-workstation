<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import {
  knowledgeLeafLabel,
  questionBankApi,
  type QuestionBankDetail,
  type QuestionBankTagType,
} from '../../api/question-bank'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'

const props = defineProps<{
  questionId: number | null
}>()
const emit = defineEmits<{
  close: []
}>()

const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const detail = ref<QuestionBankDetail | null>(null)
let controller: AbortController | null = null

// 面板标签只展示可中文解释的维度；内部编码维度（curriculum_section、canonical_knowledge_id
// 等原始编码）与无法中文解读的值一律不显示。
interface QuestionPanelTagView {
  value: string
  display: string
}

interface QuestionPanelTagGroupView {
  key: string
  label: string
  tone: string
  tags: QuestionPanelTagView[]
}

const questionPanelTagGroupDefs: { type: QuestionBankTagType; label: string; tone: string }[] = [
  { type: 'knowledge_point', label: '知识点', tone: 'accent' },
  { type: 'method', label: '解题方法', tone: 'info' },
  { type: 'thought', label: '数学思想', tone: 'success' },
  { type: 'ability', label: '能力', tone: 'warning' },
  { type: 'model', label: '模型', tone: 'purple' },
  { type: 'special_type', label: '特殊题型/考法', tone: 'orange' },
  { type: 'error_type', label: '错误类型', tone: 'danger' },
  { type: 'exam_scope', label: '教材章节/考试范围', tone: 'teal' },
  { type: 'prerequisite', label: '前置知识', tone: 'accent' },
  { type: 'teaching_stage', label: '教学阶段', tone: 'purple' },
]

// 纯 ASCII 机器编码（如 bnu24-math-g7-lower-c04-s03）不适合直接展示，视为无法识别。
function isReadableTagValue(value: string): boolean {
  return /[一-鿿]/.test(value)
}

const questionPanelTagGroups = computed<QuestionPanelTagGroupView[]>(() => {
  const current = detail.value
  if (!current) return []
  return questionPanelTagGroupDefs
    .map((def) => ({
      key: def.type,
      label: def.label,
      tone: def.tone,
      tags: current.tags
        .filter((tag) => tag.tag_type === def.type)
        .map((tag) => ({
          value: tag.tag_value,
          display: def.type === 'knowledge_point' ? knowledgeLeafLabel(tag.tag_value) : tag.tag_value,
        }))
        .filter((tag) => isReadableTagValue(tag.display)),
    }))
    .filter((group) => group.tags.length > 0)
})

// 页码取值 document 表示整份文档而非具体页码，按未记录处理。
function pageRangeText(value: string | null): string {
  return value && value !== 'document' ? value : '未记录'
}

async function load(bankQuestionId: number): Promise<void> {
  controller?.abort()
  const active = new AbortController()
  controller = active
  detail.value = null
  state.value = 'loading'
  try {
    const result = await questionBankApi.getQuestion(bankQuestionId, active.signal)
    if (active.signal.aborted) return
    detail.value = result
    state.value = 'ready'
  } catch {
    if (active.signal.aborted) return
    state.value = 'error'
  } finally {
    if (controller === active) controller = null
  }
}

function retryQuestionPanel(): void {
  if (props.questionId !== null) void load(props.questionId)
}

watch(() => props.questionId, (id) => {
  if (id === null) {
    controller?.abort()
    controller = null
    detail.value = null
    state.value = 'idle'
    return
  }
  void load(id)
}, { immediate: true })

onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <Sheet :open="questionId !== null" @update:open="(value: boolean) => { if (!value) emit('close') }">
    <SheetContent class="question-panel bank-question-sheet" overlay-class="bank-question-sheet-overlay" :aria-describedby="undefined">
      <SheetHeader class="question-panel__heading">
        <SheetTitle as="h2">{{ detail ? `第 ${detail.question_number || detail.id} 题` : '题库原题' }}</SheetTitle>
        <QuestionAnswerPreview v-if="detail" caption="答案" :question="detail" :title="`第 ${detail.question_number || detail.id} 题`" />
      </SheetHeader>
      <StatePanel
        v-if="state === 'loading'"
        kind="loading"
        title="正在打开题库原题…"
      />
      <StatePanel
        v-else-if="state === 'error'"
        kind="error"
        title="题库原题暂时无法读取"
        description="作答证据不受影响。"
        retry-label="重新加载"
        @retry="retryQuestionPanel"
      />
      <div v-else-if="detail" class="question-panel__body" role="region" tabindex="0" aria-label="题库原题详情">
        <p class="question-panel__source">{{ detail.paper_title || '未命名试卷' }}</p>
        <dl class="question-panel__facts">
          <div><dt>题型</dt><dd>{{ detail.question_type || '未分类' }}</dd></div>
          <div><dt>难度</dt><dd>{{ detail.difficulty || '待定' }}</dd></div>
          <div><dt>页码</dt><dd>{{ pageRangeText(detail.page_range) }}</dd></div>
          <div><dt>图片</dt><dd>{{ detail.has_images ? '包含' : '无' }}</dd></div>
        </dl>

        <section class="question-panel__section question-reading">
          <h3>题干</h3>
          <QuestionContentRenderer
            :blocks="detail.rich_content.question_blocks"
            :fallback="detail.question_text"
            image-alt="题目配图"
          />
        </section>

        <section v-if="detail.previews.length" class="question-panel__section">
          <h3>原卷预览</h3>
          <div class="question-panel__previews">
            <template v-for="preview in detail.previews" :key="preview.preview_type">
              <a v-if="preview.url" :href="preview.url" target="_blank" rel="noopener">
                {{ preview.preview_type === 'question' ? '打开题目原卷' : '打开答案原卷' }}
                <span v-if="preview.page_number"> · 第 {{ preview.page_number }} 页</span>
              </a>
              <span v-else>
                {{ preview.preview_type === 'question' ? '题目原卷' : '答案原卷' }}暂不可用
              </span>
            </template>
          </div>
        </section>

        <section v-if="questionPanelTagGroups.length" class="question-panel__section">
          <h3>标签</h3>
          <div class="question-panel__tag-groups">
            <section
              v-for="group in questionPanelTagGroups"
              :key="group.key"
              class="question-panel__tag-group"
              :data-tone="group.tone"
            >
              <h4>{{ group.label }}</h4>
              <ul>
                <li
                  v-for="tag in group.tags"
                  :key="tag.value"
                  :title="tag.value === tag.display ? undefined : tag.value"
                >{{ tag.display }}</li>
              </ul>
            </section>
          </div>
        </section>
      </div>
    </SheetContent>
  </Sheet>
</template>

<style scoped>
:global([data-slot="sheet-overlay"].bank-question-sheet-overlay) { z-index: var(--layer-student-sheet-mask); }
:global([data-slot="sheet-content"].bank-question-sheet) { z-index: var(--layer-student-sheet); width: min(560px, 92vw); max-width: 100%; overflow: hidden; gap: 0; }
.question-panel__heading { display: flex; flex-direction: row; align-items: center; gap: var(--space-2); padding: var(--space-2) calc(var(--control-height-large) + var(--space-5)) var(--space-2) var(--space-5); border-bottom: 1px solid var(--color-border-subtle); }
.question-panel__heading h2 { margin: 0; overflow-wrap: anywhere; font-size: var(--font-size-h3); font-weight: var(--font-weight-semibold); }
.question-panel__body { min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: var(--space-4) var(--space-5); overflow-wrap: anywhere; }
.question-panel__body:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
.question-panel__source { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.question-panel__facts { display: grid; grid-template-columns: repeat(2, 1fr); gap: var(--space-2) var(--space-4); margin: var(--space-4) 0; padding: var(--space-3); border: 1px solid var(--color-border-subtle); border-radius: var(--radius-control); background: var(--color-bg-subtle); }
.question-panel__facts div { display: flex; justify-content: space-between; gap: var(--space-3); }
.question-panel__facts dt { flex: none; color: var(--color-text-muted); }
.question-panel__facts dd { margin: 0; }
.question-panel__section { margin-top: var(--space-4); }
.question-panel__section h3 { margin: 0 0 var(--space-2); }
.question-panel__previews { display: grid; gap: var(--space-2); }
.question-panel__previews a { color: var(--color-accent-active); }
.question-panel__tag-groups { display: grid; gap: var(--space-3); }
.question-panel__tag-group h4 { margin: 0 0 var(--space-1); color: var(--color-text-secondary); font-size: var(--font-size-caption); font-weight: var(--font-weight-semibold); }
.question-panel__tag-group ul { display: flex; flex-wrap: wrap; gap: var(--space-2); margin: 0; padding: 0; list-style: none; }
.question-panel__tag-group li { padding: 3px 10px; border: 1px solid color-mix(in srgb, var(--qp-tag-tone) 32%, transparent); border-radius: 999px; background: var(--qp-tag-tint); color: var(--qp-tag-tone); font-size: var(--font-size-caption); }
.question-panel__tag-group[data-tone='accent'] { --qp-tag-tone: var(--color-accent); --qp-tag-tint: var(--color-accent-subtle); }
.question-panel__tag-group[data-tone='info'] { --qp-tag-tone: var(--color-info); --qp-tag-tint: var(--color-info-subtle); }
.question-panel__tag-group[data-tone='success'] { --qp-tag-tone: var(--color-success); --qp-tag-tint: var(--color-success-subtle); }
.question-panel__tag-group[data-tone='warning'] { --qp-tag-tone: var(--color-warning); --qp-tag-tint: var(--color-warning-subtle); }
.question-panel__tag-group[data-tone='danger'] { --qp-tag-tone: var(--color-danger); --qp-tag-tint: var(--color-danger-subtle); }
.question-panel__tag-group[data-tone='purple'] { --qp-tag-tone: color-mix(in srgb, var(--color-accent) 55%, var(--color-danger)); --qp-tag-tint: color-mix(in srgb, var(--color-accent-subtle) 55%, var(--color-danger-subtle)); }
.question-panel__tag-group[data-tone='orange'] { --qp-tag-tone: color-mix(in srgb, var(--color-warning) 55%, var(--color-danger)); --qp-tag-tint: color-mix(in srgb, var(--color-warning-subtle) 55%, var(--color-danger-subtle)); }
.question-panel__tag-group[data-tone='teal'] { --qp-tag-tone: color-mix(in srgb, var(--color-info) 55%, var(--color-success)); --qp-tag-tint: color-mix(in srgb, var(--color-info-subtle) 55%, var(--color-success-subtle)); }
</style>
