<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Download, Eye, Undo2 } from '@lucide/vue'
import ReviewLessonPluginPanel from './ReviewLessonPluginPanel.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import ReviewLessonOutline from './ReviewLessonOutline.vue'
import ReviewLessonPlayer from './ReviewLessonPlayer.vue'
import { useReviewLesson, type ReviewLessonProps } from './useReviewLesson'
import { exportsApi } from '../../api/exports'
import { LESSON_VIEWS, reviewLessonsApi, type StagePage, type Teaching, type LessonView } from '../../api/review-lessons'
import { useAssemblyStore } from '../../stores/assembly'
import '../../styles/review-lessons.css'

const props = defineProps<ReviewLessonProps>()
const emit = defineEmits<{ changeClass: [name: string] }>()
const vm = useReviewLesson(props)
const focusedItem = ref(props.focusQuestion ?? props.focusQuestions?.[0])
const priorities = computed(() => {
  const cards = vm.outlineBlocks.flatMap(block => block.cards)
  return (props.focusQuestions ?? []).map(id => ({
    id, label: id.replace(/^Q(?=\d)/i, '').replace(/\(P(\d+)\)$/i, '（$1）'),
    card: cards.find(c => c.items.some(item => item.id === id)),
  }))
})
const activePriority = computed(() => {
  const current = priorities.value.filter(p => p.card && p.card.id === vm.selectedCard?.id)
  return current.find(p => p.id === focusedItem.value) ?? current[0]
})
function selectPriority(id: string, cardId?: string) {
  if (!cardId) return
  focusedItem.value = id
  vm.selectEntry('card', cardId)
  page.value = 'diagnosis'
}
const assembly = useAssemblyStore()
const viewLabels = { chapter: '按章归类', paper: '卷面顺序', themes: '通病专题串讲' }
const downloading = ref(false)
const exportCurrent = computed(() => vm.exportState?.status === 'succeeded' && !vm.dirty &&
  vm.exportState.result.revision === vm.draft?.revision)
const page = ref<StagePage>('diagnosis')
const player = ref<InstanceType<typeof ReviewLessonPlayer>>()
const current = computed(() => vm.selectedCard?.items.find(i => i.id === focusedItem.value)
  ?? vm.selectedCard?.items.find(i => i.teaching.included) ?? vm.selectedCard?.items[0])
function navigate(id: string, target: StagePage) {
  const card = vm.outlineBlocks.flatMap(b => b.cards).find(c => c.items.some(i => i.id === id))
  if (!card) return
  selectPriority(id, card.id)
  page.value = target
}
function update(value: Teaching, target: StagePage) {
  if (!current.value) return
  current.value.teaching = value
  page.value = target
}
const handout = ref<{ print: string; download: string } | null>(null)
const handoutState = ref<'loading' | 'ready' | 'error'>('loading')
const basketSent = ref(false)
const sectionEl = ref<HTMLElement | null>(null)

function undoShortcut(event: KeyboardEvent) {
  if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing
    || event.defaultPrevented || event.key.toLowerCase() !== 'z' || !vm.undoLabel || vm.actionBusy) return
  if (!(event.target instanceof HTMLElement)
    || !event.target.closest('.rl-outline, .review-lesson__undo')
    || event.target.closest('input:not([type=checkbox]), textarea, [contenteditable="true"]')) return
  event.preventDefault()
  vm.undoOutline()
}
function measureHeight() {
  // Fill exactly the room the main scroll area leaves below the workspace,
  // counting every ancestor's bottom padding, so lesson mode never scrolls.
  const el = sectionEl.value
  const scroller = el?.closest<HTMLElement>('.main-workspace')
  if (!el || !scroller) return
  const top = el.getBoundingClientRect().top - scroller.getBoundingClientRect().top - scroller.clientTop + scroller.scrollTop
  let below = parseFloat(getComputedStyle(scroller).paddingBottom) || 0
  for (let n: HTMLElement | null = el; n && n !== scroller; n = n.parentElement) {
    const style = getComputedStyle(n)
    below += parseFloat(style.marginBottom) || 0
    if (n !== el) below += (parseFloat(style.paddingBottom) || 0) + (parseFloat(style.borderBottomWidth) || 0)
    for (let s = n.nextElementSibling as HTMLElement | null; s; s = s.nextElementSibling as HTMLElement | null) below += s.offsetHeight
  }
  const height = `${Math.max(340, Math.floor(scroller.clientHeight - top - below))}px`
  if (el.style.getPropertyValue('--rl-height') !== height) el.style.setProperty('--rl-height', height)
}
let resizeObserver: ResizeObserver | null = null
let measureFrame = 0
function scheduleMeasure() {
  if (measureFrame) return
  measureFrame = requestAnimationFrame(() => {
    measureFrame = 0
    measureHeight()
  })
}
onMounted(() => {
  scheduleMeasure()
  window.addEventListener('resize', scheduleMeasure)
  const scroller = sectionEl.value?.closest<HTMLElement>('.main-workspace')
  if (scroller && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(scheduleMeasure)
    resizeObserver.observe(scroller)
  }
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', scheduleMeasure)
  resizeObserver?.disconnect()
  cancelAnimationFrame(measureFrame)
})
watch(() => [vm.sid, vm.cls] as const, () => {
  page.value = 'diagnosis'
  handout.value = null
  basketSent.value = false
})

async function changeClass(name: string) { if (await vm.flush()) emit('changeClass', name) }

async function openHandout() {
  handoutState.value = 'loading'
  handout.value = await vm.withSavedLesson(current => Promise.resolve({
    print: reviewLessonsApi.handoutUrl(current.session_id, current.class_name, current.revision),
    download: reviewLessonsApi.handoutUrl(current.session_id, current.class_name, current.revision, true),
  }))
}
function handoutLoaded(event: Event) {
  const frame = event.currentTarget
  if (!(frame instanceof HTMLIFrameElement) || !handout.value) return
  const doc = frame.contentDocument
  if (!doc || doc.contentType !== 'text/html' || doc.URL === 'about:blank') {
    handoutState.value = 'error'
    return
  }
  handoutState.value = 'ready'
  doc.addEventListener('keydown', key => {
    if (key.key !== 'Escape' || key.isComposing || key.defaultPrevented) return
    key.preventDefault()
    handout.value = null
  })
}
async function addToBasket() {
  const count = await vm.withSavedLesson(async current => {
    const ids = await reviewLessonsApi.basketIds(current.session_id, current.class_name, current.revision)
    if (!ids.length) return null
    if (assembly.loadState === 'idle' || assembly.loadState === 'error') await assembly.load()
    if (assembly.loadState === 'error' || assembly.loadState === 'loading') {
      throw new Error(assembly.message || '组卷篮正在读取，请稍后重试。')
    }
    await assembly.whenSaved()
    const pending = ids.filter(id => !assembly.draft.basket_ids.includes(id))
    if (pending.length && !await assembly.addQuestions(pending)) {
      const reason = assembly.message || '组卷篮保存失败。'
      // 已恢复的规则提示由本页展示，不把本次送题的提示带到别的页面。
      if (assembly.saveState === 'idle') assembly.message = ''
      throw new Error(reason)
    }
    return pending.length
  })
  if (count === null) {
    if (!vm.error && !vm.saveError) vm.notice = '本课当前没有可加入组卷篮的已选变式题。'
    return
  }
  vm.notice = count ? `已将 ${count} 道变式题加入组卷篮。` : '已选变式题都在组卷篮中。'
  basketSent.value = true
}
async function download() {
  const jobId = vm.exportJob
  if (!jobId || !exportCurrent.value) return
  downloading.value = true; vm.error = ''
  try {
    const result = await exportsApi.downloadJobFile(jobId)
    if (vm.exportJob !== jobId || !exportCurrent.value) return
    const url = URL.createObjectURL(result.blob)
    const link = document.createElement('a'); link.href = url; link.download = result.filename; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    vm.notice = 'HTML 已开始下载。课件可独立打开，本机下载副本按现有规则回收。'
  } catch (f) { vm.error = f instanceof Error ? f.message : '下载未完成，可重新导出。' }
  finally { downloading.value = false }
}
</script>

<template>
  <section ref="sectionEl" class="review-lesson" aria-label="考后讲评编排" data-testid="review-lesson-workspace" @keydown="undoShortcut">
    <header class="review-lesson__toolbar">
      <AppClassFilter :model-value="vm.cls" :classes="vm.classNames" all-value="" aria-label="讲评班级范围"
        :disabled="vm.loading || vm.creating || vm.actionBusy" @change="changeClass($event ?? '')" />

      <p v-if="vm.saveError || (vm.draft && vm.error)" class="review-lesson__warning app-notice" role="alert">{{ (vm.draft && vm.error) || vm.saveError }}</p>
      <p v-if="vm.notice" class="review-lesson__notice app-notice" role="status">{{ vm.notice }}</p>
      <span class="review-lesson__spacer" />
      <AppButton v-if="vm.draft" class="review-lesson__undo" size="small" :disabled="vm.actionBusy || !vm.undoLabel"
        :title="vm.undoLabel ? `撤销上次${vm.undoLabel}（大纲内 Ctrl+Z）` : '暂无可撤销的大纲操作'"
        aria-keyshortcuts="Control+Z" @click="vm.undoOutline">
        <template #leading><Undo2 :size="15" aria-hidden="true" /></template>撤销
      </AppButton>
      <span class="review-lesson__save" :class="{ 'has-error': vm.saveError }" role="status">{{ vm.saveStatus }}</span>
      <AppButton v-if="vm.saveError" size="small" :disabled="vm.actionBusy" @click="vm.flush">重试保存</AppButton>
      <AppButton v-else-if="vm.draft" size="small" :disabled="vm.saving || vm.actionBusy || !vm.dirty" @click="vm.flush">保存</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openHandout">教师手持讲评单</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.included.length || vm.actionBusy" @click="vm.exportLesson('share')">导出脱敏版</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.included.length || vm.actionBusy" @click="vm.exportLesson('classroom')"><Download :size="15" />导出教室版</AppButton>
      <AppButton v-if="vm.draft" variant="primary" size="small" :disabled="!vm.included.length || vm.actionBusy" @click="player?.present()"><Eye :size="15" />全屏上课</AppButton>
    </header>
    <nav v-if="priorities.length" class="review-lesson__priorities" aria-label="工作台讲评重点">
      工作台重点
      <AppButton v-for="p in priorities" :key="p.id" :variant="p === activePriority ? 'secondary' : 'ghost'"
        size="small" :aria-pressed="p === activePriority" :disabled="!p.card || vm.actionBusy"
        @click="selectPriority(p.id, p.card?.id)">第 {{ p.label }} 题</AppButton>
    </nav>
    <StatePanel v-if="vm.loading" kind="loading" :title="vm.syncingScores ? '正在同步成绩' : '正在读取讲评稿'" />
    <StatePanel v-else-if="!vm.draft && vm.error" kind="error" title="讲评暂时无法读取" :description="vm.error" retry-label="重新读取" @retry="vm.load()" />
    <StatePanel v-else-if="!vm.draft" kind="empty" title="起草课堂讲评"
      description="可按章节、卷面顺序或反复通病选题，按题选择原卷和变式。起草、保存、预览和导出均不调用 AI。"
      :detail="vm.legacyDraft ? '本范围有一份旧版讲评稿，已原样保留。' : undefined">
      <template #actions>
        <AppButton variant="primary" :loading="vm.creating" loading-label="正在起草讲评" data-testid="lesson-create" @click="vm.create">起草本范围讲评</AppButton>
      </template>
    </StatePanel>
    <template v-else-if="vm.deck">
      <div class="review-lesson__scope-summary">
        <span role="status">{{ vm.sourceChanged ? '成绩待同步' : '成绩已同步' }}</span>
        <span>{{ vm.draft.student_count }} 人 · 已选 {{ vm.included.length }} 问</span>
        <label><input v-model="vm.deck.settings.opening" type="checkbox" :disabled="vm.actionBusy"> 开场考情</label>
        <span class="review-lesson__spacer" />
        <span>教室版含姓名</span>
        <button class="app-text-action" :disabled="!vm.hasVariants || vm.actionBusy" @click="addToBasket">变式送入组卷篮</button>
        <RouterLink v-if="basketSent" class="app-text-action" to="/question-assembly">去组卷篮排版</RouterLink>
      </div>
      <div class="review-lesson__layout" :inert="vm.actionBusy">
        <div class="rl-left">
          <select aria-label="讲评主线" :value="vm.deck.view" @change="vm.setView(($event.target as HTMLSelectElement).value as LessonView)">
            <option v-for="view in LESSON_VIEWS" :key="view" :value="view">{{ viewLabels[view] }}</option>
          </select>
          <ReviewLessonOutline :blocks="vm.outlineBlocks" :view="vm.deck.view" :focus-item="current?.id"
            :selected-id="vm.selectedCard?.id ?? null" :priorities="focusQuestions ?? []"
            :on-select="selectPriority" :on-batch="vm.selectItems" :on-move="vm.moveCard" />
        </div>
        <div class="rl-center">
          <ReviewLessonPlayer v-if="vm.included.length" ref="player" :deck="vm.deck" :draft="vm.draft"
            :page="page" :question="current?.teaching.included ? current.id : null" @navigate="navigate" />
          <p v-else>勾选左侧题目，开始预览本课。</p>
        </div>
        <ReviewLessonPluginPanel v-if="vm.selectedCard && current" :key="vm.draft.source_id"
          :item="current" :card="vm.selectedCard" :draft="vm.draft" @update="update" />
      </div>
      <div v-if="vm.exportState" class="review-lesson__export-status" role="status">
        <span v-if="!vm.terminal(vm.exportState.status)">{{ vm.exportState.detail || '课件正在等待或装配' }} · {{ Math.round(vm.exportState.progress * 100) }}%</span>
        <span v-else-if="vm.exportState.status === 'succeeded'">
          {{ exportCurrent ? (vm.exportMode === 'share' ? '脱敏版已生成' : '教室版已生成，含学生姓名') : '讲评稿已更新，重新导出即可下载当前课件。' }}
        </span>
        <span v-else>{{ vm.exportState.error || '本次导出已取消。讲评稿仍保留。' }}</span>
        <AppButton v-if="!vm.terminal(vm.exportState.status)" size="small" @click="vm.cancelExport">取消导出</AppButton>
        <template v-if="exportCurrent">
          <AppButton size="small" :loading="downloading" data-testid="lesson-download" @click="download">下载 HTML</AppButton>
          <a class="app-text-action" :href="vm.htmlUrl(vm.exportJob!)" target="_blank" rel="noopener">打开课件</a>
        </template>
      </div>

      <AppDialog :open="!!handout" title="教师手持讲评单 · 含学生名单" width="wide" @update:open="!$event && (handout = null)">
        <template #header-extra>
          <a v-if="handout" class="app-text-action" :href="handout.download">下载教师单 HTML</a>
        </template>
        <StatePanel v-if="handoutState === 'error'" compact kind="error" title="教师手持讲评单暂时无法读取"
          retry-label="重新读取" @retry="handoutState = 'loading'" />
        <template v-else-if="handout">
          <StatePanel v-if="handoutState === 'loading'" compact kind="loading" title="正在读取教师手持讲评单" />
          <iframe v-show="handoutState === 'ready'" class="review-lesson__handout"
            :src="handout.print" title="教师手持讲评单打印预览" @load="handoutLoaded" />
        </template>
      </AppDialog>
    </template>
  </section>
</template>
