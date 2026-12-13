<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { RouterLink } from 'vue-router'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppSelect from '../design-system/AppSelect.vue'
import { useAssemblyEdits } from './assembly-edits'
import { useSheetNavigation } from './sheet-navigation'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import QuestionBasketButton from '../question-bank/QuestionBasketButton.vue'
import { ArrowUp, ArrowDown, Ellipsis, Undo2 } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { Checkbox as TCheckbox, Option as TOption } from 'tdesign-vue-next'
import { computed, nextTick, ref, watch } from 'vue'

import type { AssemblyQuestion } from '../../api/assembly'
import { useAssemblyStore } from '../../stores/assembly'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import {
  SHEET_CHUNK_SIZE,
  answerSpaceLines,
  canonicalTypeGroup,
  extractPrintedAnswer,
  stripLeadingPrint,
  stripStemBlocks,
  useSheetSections,
  type SheetSection,
} from './assembly-sheet'

const props = defineProps<{ variant: 'page' | 'drawer'; swap?: boolean; showMeta?: boolean }>()
const emit = defineEmits<{ replace: [id: number]; pick: [] }>()
const { edit, undoLabel, undo } = useAssemblyEdits()

const assembly = useAssemblyStore()
const { sheetSections, editableSections } = useSheetSections()
const wrapRef = ref<HTMLElement | null>(null)

// 显示题目信息：抽屉默认开，整页默认关；由局部勾选切换。
const metaOn = ref(props.showMeta ?? props.variant === 'drawer')

function setPreviewMode(mode: 'student' | 'teacher'): void {
  if (assembly.draft.preview_mode !== mode) void assembly.updateSettings({ preview_mode: mode })
}

// 题号与轨道按卷面显示顺序编号（与导出的卷面阅读顺序一致）。
const {
  current: inViewId, offset, toolbar, rail, chunks, navigate, jump, reveal, question: questionElement, preservePosition,
  questions: displayQuestions, numbers: displayIndexById,
} = useSheetNavigation(wrapRef, sheetSections)
watch([metaOn, () => assembly.draft.preview_mode], preservePosition)
const missingQuestions = computed(() => {
  const missing = new Set(assembly.missingQuestionIds)
  return assembly.draft.order_ids.flatMap((id, index) => missing.has(id) ? [{ id, position: index + 1 }] : [])
})
const visibleAnswers = ref(SHEET_CHUNK_SIZE)
const answerPreviews = new WeakMap<AssemblyQuestion, string | null>()
const sectionChoices = computed(() => editableSections.value.map((section, index) => ({
  label: `${index + 1}. ${section.title}`,
  value: section.id,
})))

const sources = computed(() => assembly.draft.assembly_context?.sources ?? {})
const violations = computed(() => assembly.draft.rule_violations ?? [])
function violationsFor(questionId: number) {
  return violations.value.filter((violation) => violation.question_id === questionId)
}
function metaLine(question: AssemblyQuestion): string {
  const source = sources.value[question.id]
  const origin = source ? (source.original ? '原题 ' : '补 ') + source.label : '手动选题'
  return `${question.question_type || '未分类'} · 难度 ${question.difficulty ?? '待定'} · ${origin}`
}
function printedAnswer(question: AssemblyQuestion) {
  if (!answerPreviews.has(question)) answerPreviews.set(question, extractPrintedAnswer(question.answer_text ?? ''))
  return answerPreviews.get(question)
}
function neighborOf(question: AssemblyQuestion, direction: -1 | 1) {
  const index = displayIndexById.value.get(question.id)
  if (!index) return
  const neighbor = displayQuestions.value[index - 1 + direction]
  if (assembly.draft.layout_mode === 'grouped_by_type' &&
    canonicalTypeGroup(neighbor?.question_type) !== canonicalTypeGroup(question.question_type)) return
  return neighbor
}
function moveTo(id: number, section: string, anchor: number | null, position: 'before' | 'after', fromRail = false) {
  const changesSection = section !== currentSectionId(id)
  const pending = edit(changesSection ? '移动分节' : '调序', () => assembly.moveQuestionToSlot(id, section, anchor, position))
  reveal(id)
  void nextTick(() => {
    const node = questionElement(id)
    const active = document.activeElement
    if (fromRail || !node?.contains(active) || active?.matches(':disabled')) {
      void jump(id, fromRail ? 'rail' : 'tools')
    } else {
      active?.scrollIntoView({ block: 'nearest' })
    }
  })
  return pending
}
function moveDisplay(question: AssemblyQuestion, direction: -1 | 1, fromRail = false) {
  const neighbor = neighborOf(question, direction)
  if (!neighbor) return
  const target = assembly.draft.layout_mode === 'sections' ? neighbor.id : question.id
  void moveTo(question.id, currentSectionId(target), neighbor.id, direction < 0 ? 'before' : 'after', fromRail)
}
function moveToSection(id: number, section: string) {
  const next = section === 'unassigned' ? '' : section
  if (next !== currentSectionId(id)) void moveTo(id, next, null, 'after')
}
function railKey(event: KeyboardEvent, question: AssemblyQuestion) {
  if (event.altKey && !event.ctrlKey && !event.metaKey && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
    event.preventDefault()
    moveDisplay(question, event.key === 'ArrowUp' ? -1 : 1, true)
  } else navigate(event, question.id)
}
function closeTools(event: KeyboardEvent) {
  const details = event.currentTarget as HTMLDetailsElement
  if (!details.open || (event.target as HTMLElement).closest('.app-select')) return
  event.preventDefault()
  event.stopPropagation()
  details.open = false
  details.querySelector('summary')?.focus({ preventScroll: true })
}
async function removeQuestion(id: number) {
  const index = displayIndexById.value.get(id)
  const neighbor = index && (displayQuestions.value[index] ?? displayQuestions.value[index - 2])
  const pending = edit('移出', () => assembly.removeQuestion(id))
  await nextTick()
  if (neighbor) {
    reveal(neighbor.id)
    await nextTick()
    questionElement(neighbor.id)?.querySelector('summary')?.focus()
  } else wrapRef.value?.querySelector<HTMLElement>('button, a')?.focus()
  await pending
}

function chipClass(question: AssemblyQuestion): string {
  const group = canonicalTypeGroup(question.question_type)
  return group === '选择题' ? 'aps-chip--c' : group === '填空题' ? 'aps-chip--f' : 'aps-chip--s'
}

// ---- 拖拽排序：卷面按 clientY 中点给前/后指示，题号轨道用同一套规则 ----
const draggedId = ref<number | null>(null)
const dropTarget = ref<{ sectionId: string; anchorId: number | null; position: 'before' | 'after' } | null>(null)
const railDropTarget = ref<{ anchorId: number; position: 'before' | 'after' } | null>(null)

function currentSectionId(questionId: number): string {
  const section = assembly.draft.sections.find(
    (item) => item.id !== 'unassigned' && item.question_ids.includes(questionId),
  )
  return section?.id ?? ''
}

function sectionIdForSheetDrop(group: SheetSection, dragged: number): string {
  // 手动分节：落到哪个节就属于哪个节；其他排版保留题目当前分节，不悄悄摘掉。
  if (assembly.draft.layout_mode === 'sections') return group.id === 'unassigned' || group.id === 'all' ? '' : group.id
  return currentSectionId(dragged)
}

function sameTypeGroup(anchorId: number): boolean {
  if (draggedId.value === null) return false
  const dragged = assembly.questionMap.get(draggedId.value)
  const anchor = assembly.questionMap.get(anchorId)
  return canonicalTypeGroup(dragged?.question_type) === canonicalTypeGroup(anchor?.question_type)
}

function startDrag(questionId: number): void {
  draggedId.value = questionId
}
function endDrag(): void {
  draggedId.value = null
  dropTarget.value = null
  railDropTarget.value = null
}

function dragOverQuestion(event: DragEvent, group: SheetSection, anchorId: number): void {
  if (draggedId.value === null || draggedId.value === anchorId
    || (assembly.draft.layout_mode === 'grouped_by_type' && !sameTypeGroup(anchorId))) {
    dropTarget.value = null
    return
  }
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  dropTarget.value = {
    sectionId: sectionIdForSheetDrop(group, draggedId.value),
    anchorId,
    position: event.clientY < rect.top + rect.height / 2 ? 'before' : 'after',
  }
}

function dragOverSectionEnd(group: SheetSection): void {
  if (draggedId.value === null || assembly.draft.layout_mode === 'grouped_by_type') {
    dropTarget.value = null
    return
  }
  const last = group.questions[group.questions.length - 1]
  dropTarget.value = {
    sectionId: sectionIdForSheetDrop(group, draggedId.value),
    anchorId: last && last.id !== draggedId.value ? last.id : null,
    position: 'after',
  }
}

function dropOnSheet(): void {
  const dragged = draggedId.value
  const target = dropTarget.value
  endDrag()
  if (dragged === null || target === null) return
  void moveTo(dragged, target.sectionId, target.anchorId, target.position)
}

function dragOverRail(event: DragEvent, anchorId: number): void {
  if (draggedId.value === null || draggedId.value === anchorId
    || (assembly.draft.layout_mode === 'grouped_by_type' && !sameTypeGroup(anchorId))) {
    railDropTarget.value = null
    return
  }
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect()
  railDropTarget.value = {
    anchorId,
    position: event.clientY < rect.top + rect.height / 2 ? 'before' : 'after',
  }
}

function dropOnRail(): void {
  const dragged = draggedId.value
  const target = railDropTarget.value
  endDrag()
  if (dragged === null || target === null) return
  const sectionId = assembly.draft.layout_mode === 'sections'
    ? currentSectionId(target.anchorId)
    : currentSectionId(dragged)
  void moveTo(dragged, sectionId, target.anchorId, target.position, true)
}

async function reloadQuestions() {
  const previous = assembly.message
  await assembly.loadQuestions(true)
  if (assembly.questionsState !== 'error' && assembly.saveState === 'idle' && assembly.message === previous) {
    assembly.message = ''
  }
}
</script>

<template>
  <div ref="wrapRef" class="aps" :class="`aps--${variant}`" :style="{ '--aps-offset': offset + 'px' }">
    <StatePanel v-if="assembly.loadState === 'error'" kind="error" compact title="试卷篮暂时无法读取"
      retry-label="重新读取" @retry="assembly.load()" />
    <StatePanel v-else-if="assembly.questionsState === 'error'" kind="error" compact title="卷面题目暂时无法读取"
      description="试卷中的题目仍保留。" retry-label="重新读取题目" @retry="reloadQuestions" />
    <StatePanel v-else-if="assembly.loadState === 'loading' || (assembly.questionsState === 'loading' && !displayQuestions.length)"
      kind="loading" compact title="正在读取卷面题目…" />
    <StatePanel v-else-if="!assembly.selectedQuestionCount" kind="empty" title="试卷篮为空" :compact="variant === 'drawer'"
      :description="variant === 'drawer' ? '关闭试卷篮后，可以继续选题。' : '从班级失分题开始配题，或直接从题库选题。'">
      <template #actions>
        <template v-if="variant === 'page'">
          <AppButton variant="primary" @click="emit('pick')">去班级组卷</AppButton>
          <AppButton :as="RouterLink" :to="{ path: '/question-bank', query: { tab: 'tag' } }">去题库选题</AppButton>
        </template>
        <AppButton v-else-if="undoLabel" variant="secondary" size="small" @click="undo">撤销{{ undoLabel }}</AppButton>
      </template>
    </StatePanel>
    <template v-else>
    <div ref="toolbar" class="aps-modes">
      <div class="app-segmented" role="group" aria-label="预览版本">
        <button type="button" :aria-pressed="assembly.draft.preview_mode !== 'teacher'" @click="setPreviewMode('student')">学生版</button>
        <button type="button" :aria-pressed="assembly.draft.preview_mode === 'teacher'" @click="setPreviewMode('teacher')">教师版</button>
      </div>
      <QuestionAnswerPreview v-if="assembly.draft.preview_mode === 'teacher' && displayQuestions.length" label="全卷答案" size="default" title="教师版 · 全卷答案">
        <section v-for="(question, index) in displayQuestions.slice(0, visibleAnswers)" :key="question.id" class="aps-answer-entry">
          <h3>第 {{ index + 1 }} 题</h3>
          <QuestionContentRenderer :blocks="question.rich_content?.answer_blocks" :fallback="question.answer_text"
            empty-label="暂未录入答案" image-alt="试卷答案配图" typeset-text />
        </section>
        <AppButton v-if="displayQuestions.length > visibleAnswers" variant="ghost" @click="visibleAnswers += SHEET_CHUNK_SIZE">
          继续查看后 {{ Math.min(SHEET_CHUNK_SIZE, displayQuestions.length - visibleAnswers) }} 题
        </AppButton>
      </QuestionAnswerPreview>
      <TCheckbox class="aps-meta-toggle" v-model="metaOn">显示题目信息</TCheckbox>
      <span v-if="assembly.questionsState === 'loading'" role="status">正在读取题目…</span>
      <template v-if="variant === 'drawer'">
        <span v-if="assembly.saveState === 'saving'" role="status">正在保存…</span>
        <AppButton v-else-if="undoLabel" size="small" variant="ghost" @click="undo">
          <template #leading><Undo2 :size="15" aria-hidden="true" /></template>撤销{{ undoLabel }}
        </AppButton>
      </template>
      <span v-if="variant === 'page' && displayQuestions.length" class="aps-nav-hint">拖动题号调序</span>
      <AppHelpTooltip v-if="displayQuestions.length" label="题号导航与调序">
        <p>点击题号定位。聚焦题号后，用 ↑ ↓ 切题，Home / End 跳至首题或末题，Alt + ↑ ↓ 移动当前题。</p>
        <p v-if="assembly.draft.layout_mode === 'grouped_by_type'">按题型归组时，只能在同一题型内调序。</p>
        <p v-else-if="assembly.draft.layout_mode === 'sections'">可将题目拖到不同分节，也可以从“更多操作”选择分节。</p>
        <p v-else>拖动题号或题目可调序，也可用“更多操作”逐题移动。</p>
      </AppHelpTooltip>
    </div>
    <ul v-if="missingQuestions.length" class="aps-missing-list print:hidden" aria-label="草稿中不可用的题目">
      <li v-for="question in missingQuestions" :key="question.id">
        <strong>草稿第 {{ question.position }} 题</strong>
        <span>题目已不可用</span>
        <QuestionBasketButton v-if="variant === 'page'" size="small" pressed
          :label="`移出草稿第 ${question.position} 题`" @click="removeQuestion(question.id)" />
      </li>
    </ul>
    <div v-if="displayQuestions.length" class="aps-wrap">
      <nav ref="rail" class="aps-rail" aria-label="题号导航">
      <TransitionGroup name="fx-list">
        <button
          v-for="question in displayQuestions"
          :key="question.id"
          type="button"
          class="aps-chip"
          :data-chip="question.id"
          :aria-label="`第 ${displayIndexById.get(question.id)} 题 · ${question.question_type || '未分类'}`"
          :aria-current="inViewId === question.id ? 'location' : undefined"
          :tabindex="(inViewId ?? displayQuestions[0]?.id) === question.id ? 0 : -1"
          aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"
          :class="[chipClass(question), {
            'is-current': inViewId === question.id,
            'is-drop-before': railDropTarget?.anchorId === question.id && railDropTarget.position === 'before',
            'is-drop-after': railDropTarget?.anchorId === question.id && railDropTarget.position === 'after',
          }]"
          draggable="true"
          :title="`第 ${displayIndexById.get(question.id)} 题 · ${question.question_type || '未分类'}`"
          @click="jump(question.id)"
          @keydown="railKey($event, question)"
          @dragstart="startDrag(question.id)"
          @dragend="endDrag"
          @dragover.prevent.stop="dragOverRail($event, question.id)"
          @drop.prevent.stop="dropOnRail()"
        >{{ displayIndexById.get(question.id) }}</button>
      </TransitionGroup>
      </nav>
      <article class="assembly-sheet" :class="`assembly-sheet--${variant}`">
        <header v-if="variant === 'page'">
          <h2>{{ assembly.draft.title || '未命名试卷' }}</h2>
          <p>{{ assembly.draft.header_text || '姓名：__________　班级：__________　日期：__________' }}</p>
        </header>
        <section
          v-for="section in chunks"
          :key="section.id"
          class="aps-section"
          :class="{ 'is-drop-end': dropTarget?.sectionId === section.id && dropTarget.anchorId === null }"
          @dragover.prevent="dragOverSectionEnd(section)"
          @drop.prevent="dropOnSheet()"
        >
          <h3 v-if="section.title && section.id !== 'all'">{{ section.title }}</h3>
          <template v-for="range in section.ranges" :key="range.start">
          <AppButton v-if="!range.shown" variant="secondary" class="assembly-sheet__more"
            @click="jump(section.questions[range.start]!.id, 'tools')">
            加载更多题目（还有 {{ range.end - range.start }} 题）
          </AppButton>
          <TransitionGroup v-else name="fx-list">
          <div
            v-for="question in section.questions.slice(range.start, range.end)"
            :key="question.id"
            class="aps-q"
            :data-qid="question.id"
            :class="{
              'is-drag-source': draggedId === question.id,
              'is-drop-before': dropTarget?.anchorId === question.id && dropTarget.position === 'before',
              'is-drop-after': dropTarget?.anchorId === question.id && dropTarget.position === 'after',
            }"
            draggable="true"
            @dragstart="startDrag(question.id)"
            @dragend="endDrag"
            @dragover.prevent.stop="dragOverQuestion($event, section, question.id)"
            @drop.prevent.stop="dropOnSheet()"
          >
            <span class="aps-q__num">{{ displayIndexById.get(question.id) }}.</span>
            <div class="aps-q__stem">
              <QuestionContentRenderer
                :blocks="stripStemBlocks(question.rich_content?.question_blocks)"
                :fallback="stripLeadingPrint(question.question_text ?? '')"
                image-alt="试卷题目配图"
                paper-media-flow
                :compact-media-with-text="answerSpaceLines(question.question_type) === 0"
              />
            </div>
            <details class="aps-tools" @keydown.esc="closeTools">
              <summary class="app-icon-button" data-size="small" title="更多操作"
                :aria-label="`第 ${displayIndexById.get(question.id)} 题的更多操作`">
                <Ellipsis :size="16" aria-hidden="true" />
              </summary>
              <div class="aps-tools__actions">
                <AppSelect v-if="assembly.draft.layout_mode === 'sections' && sectionChoices.length" v-select-input
                  :value="currentSectionId(question.id) || 'unassigned'" :aria-label="`第 ${displayIndexById.get(question.id)} 题移至分节`"
                  @change="moveToSection(question.id, String($event))">
                  <TOption v-for="choice in sectionChoices" :key="choice.value" :value="choice.value" :label="choice.label" />
                  <TOption value="unassigned" label="未分节" />
                </AppSelect>
                <AppIconButton size="small"
                  type="button"
                  :label="`上移第 ${displayIndexById.get(question.id)} 题`"
                  :disabled="!neighborOf(question, -1)"
                  @click="moveDisplay(question, -1)"
                ><ArrowUp :size="16" aria-hidden="true" /></AppIconButton>
                <AppIconButton size="small"
                  type="button"
                  :label="`下移第 ${displayIndexById.get(question.id)} 题`"
                  :disabled="!neighborOf(question, 1)"
                  @click="moveDisplay(question, 1)"
                ><ArrowDown :size="16" aria-hidden="true" /></AppIconButton>
                <AppButton v-if="swap && sources[question.id]" type="button" size="small" variant="ghost" @click="emit('replace', question.id)">换一题</AppButton>
                <AppButton variant="ghost" class="is-danger" size="small" @click="removeQuestion(question.id)">移出试卷篮</AppButton>
              </div>
            </details>
            <Transition name="fx-disclosure">
              <p v-if="metaOn" class="aps-meta">{{ metaLine(question) }}</p>
            </Transition>
            <p
              v-for="violation in violationsFor(question.id)"
              :key="violation.code"
              class="aps-violation"
            >超出：{{ violation.message }}</p>
            <div
              v-if="variant === 'page' && answerSpaceLines(question.question_type) > 0"
              class="assembly-sheet__answer-space"
              aria-hidden="true"
            ></div>
            <Transition name="fx-disclosure">
              <div v-if="assembly.draft.preview_mode === 'teacher'" class="assembly-sheet__answer aps-answer">
                <div v-if="printedAnswer(question)" class="aps-answer__short">
                  <strong>答案：</strong>
                  <QuestionHtmlBlock :html="printedAnswer(question)!" typeset-text />
                </div>
                <QuestionAnswerPreview :title="`试卷第 ${displayIndexById.get(question.id)} 题`" :question="question" />
              </div>
            </Transition>
          </div>
          </TransitionGroup>
          </template>
          <p v-if="!section.questions.length" class="aps-empty">拖动题目到此节，或在题目“更多操作”中选择此节</p>
        </section>
      </article>
    </div>
    </template>
  </div>
</template>
