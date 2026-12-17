<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { Download, Eye, Undo2 } from '@lucide/vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { vSelectInput } from '../../lib/utils'
import AppSelect from '../design-system/AppSelect.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import ReviewLessonOutline from './ReviewLessonOutline.vue'
import ReviewLessonPlayer from './ReviewLessonPlayer.vue'
import { useReviewLesson, type ReviewLessonProps } from './useReviewLesson'
import { exportsApi } from '../../api/exports'
import { LESSON_VIEWS, reviewLessonsApi, type ClassroomDeck } from '../../api/review-lessons'
import { useAssemblyStore } from '../../stores/assembly'
import '../../styles/review-lessons.css'

const props = defineProps<ReviewLessonProps>()
const emit = defineEmits<{ changeClass: [name: string] }>()
const vm = useReviewLesson(props)
const assembly = useAssemblyStore()
const viewLabels = { chapter: '按章', paper: '卷面顺序', themes: '按通病串讲' }
const downloading = ref(false)
const exportCurrent = computed(() => vm.exportState?.status === 'succeeded' && !vm.dirty &&
  vm.exportState.result.revision === vm.draft?.revision)
const classroom = shallowRef<ClassroomDeck | null>(null)
const cardPreview = shallowRef<ClassroomDeck | null>(null)
const cardLoading = ref(false)
const cardError = ref('')
const previewRetry = ref(0)
const handout = ref<{ print: string; download: string } | null>(null)
const handoutState = ref<'loading' | 'ready' | 'error'>('loading')
const basketSent = ref(false)
const sectionEl = ref<HTMLElement | null>(null)
function toggleChoice<T>(values: T[], key: T, checked: boolean) {
  const index = values.indexOf(key)
  if (checked && index < 0) values.push(key)
  if (!checked && index >= 0) values.splice(index, 1)
}
function undoShortcut(event: KeyboardEvent) {
  if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing
    || event.defaultPrevented || event.key.toLowerCase() !== 'z' || !vm.undoLabel || vm.actionBusy) return
  if (!(event.target instanceof HTMLElement)
    || !event.target.closest('.review-lesson__modules, .review-lesson__undo')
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
  const height = `${Math.max(420, Math.floor(scroller.clientHeight - top - below))}px`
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
  classroom.value = null
  handout.value = null
  basketSent.value = false
})
watch(() => [vm.sid, vm.cls, vm.draft?.revision, vm.selectedCard?.id, vm.selectedCard?.tier, previewRetry.value] as const,
  ([sid, cls, revision, cardId, tier], _, onCleanup) => {
    const abort = new AbortController()
    onCleanup(() => abort.abort())
    cardPreview.value = null
    cardError.value = ''
    cardLoading.value = !!revision && !!cardId && tier !== '不讲'
    if (!revision || !cardId || tier === '不讲') return
    void reviewLessonsApi.classroom(sid, cls, revision, cardId, abort.signal)
      .then(deck => { if (!abort.signal.aborted) cardPreview.value = deck })
      .catch(() => { if (!abort.signal.aborted) cardError.value = '题卡预览暂时无法读取。' })
      .finally(() => { if (!abort.signal.aborted) cardLoading.value = false })
  }, { immediate: true },
)
async function changeClass(name: string) { if (await vm.flush()) emit('changeClass', name) }
async function openPreview() {
  classroom.value = await vm.withSavedLesson(current =>
    reviewLessonsApi.classroom(current.session_id, current.class_name, current.revision))
}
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
      throw new Error(assembly.message || '试卷篮正在读取，请稍后重试。')
    }
    await assembly.whenSaved()
    const pending = ids.filter(id => !assembly.draft.basket_ids.includes(id))
    if (pending.length && !await assembly.addQuestions(pending)) {
      const reason = assembly.message || '试卷篮保存失败。'
      // 已恢复的规则提示由本页展示，不把本次送题的提示带到别的页面。
      if (assembly.saveState === 'idle') assembly.message = ''
      throw new Error(reason)
    }
    return pending.length
  })
  if (count === null) {
    if (!vm.error && !vm.saveError) vm.notice = '本课当前没有可加入试卷篮的已选变式题。'
    return
  }
  vm.notice = count ? `已将 ${count} 道变式题加入试卷篮。` : '已选变式题都在试卷篮中。'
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
      <div v-if="vm.deck" class="app-segmented" role="group" aria-label="编排视图">
        <button v-for="view in LESSON_VIEWS" :key="view" type="button" :disabled="vm.actionBusy"
          :aria-pressed="vm.deck.view === view" @click="vm.setView(view)">{{ viewLabels[view] }}</button>
      </div>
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
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openPreview"><Eye :size="15" />全屏预览</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openHandout">教师手持讲评单</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" :loading="vm.pendingExport" @click="vm.exportLesson"><Download :size="15" />导出 HTML 课件</AppButton>
    </header>
    <StatePanel v-if="vm.loading" kind="loading" :title="vm.syncingScores ? '正在同步成绩' : '正在读取讲评稿'" />
    <StatePanel v-else-if="!vm.draft && vm.error" kind="error" title="讲评暂时无法读取" :description="vm.error" retry-label="重新读取" @retry="vm.load()" />
    <StatePanel v-else-if="!vm.draft" kind="empty" title="起草课堂讲评"
      description="可按章节、卷面顺序或反复通病选题，安排精讲和略讲。起草、保存、预览和导出均不调用 AI。"
      :detail="vm.legacyDraft ? '本范围有一份旧版讲评稿，已原样保留。新版讲评不读取它。' : undefined">
      <template #actions>
        <AppButton variant="primary" :loading="vm.creating" loading-label="正在起草讲评" data-testid="lesson-create" @click="vm.create">起草本范围讲评</AppButton>
      </template>
    </StatePanel>
    <template v-else-if="vm.deck">
      <div class="review-lesson__scope-summary">
        <span>{{ vm.draft.title }} · {{ vm.draft.student_count }} 名学生</span>
        <span role="status">已安排 {{ vm.arrangedCount }}/{{ vm.cardCount }} 道题卡</span>
        <span v-if="!vm.arrangedCount" class="review-lesson__next">勾选题卡并包含至少一问后，可预览和导出。</span>
        <span v-for="(n, i) in vm.deck.data_level.notices" :key="i" class="rl-note">{{ n }}</span>
        <span class="review-lesson__spacer" />
        <span role="status">{{ vm.sourceChanged ? '成绩待同步' : '成绩已同步' }}</span>
      </div>
      <div class="review-lesson__settings" aria-label="课堂设置">
        <label><input v-model="vm.deck.settings.opening" type="checkbox" :disabled="vm.actionBusy" />开场考情</label>
        <label title="关闭后，本机投屏和导出课件只显示人数。">
          <input v-model="vm.deck.settings.theme_names" type="checkbox" :disabled="vm.actionBusy" />通病页显示人名
        </label>
        <label><input v-model="vm.deck.settings.recap" type="checkbox" :disabled="vm.actionBusy" />收尾复盘</label>
        <label title="需同时开启开场考情和通病页显示人名">
          <input v-model="vm.deck.settings.praise_names" type="checkbox"
            :disabled="vm.actionBusy || !vm.deck.settings.opening || !vm.deck.settings.theme_names" />开场表扬亮名
        </label>
        <span v-if="vm.deck.settings.theme_names" class="review-lesson__next">投屏和导出课件含学生姓名</span>
        <span class="review-lesson__spacer" />
        <span v-if="vm.preparing" role="status">正在准备课堂资料…</span>
        <AppButton size="small" :disabled="!vm.hasVariants || vm.actionBusy" @click="addToBasket">将已选变式送入试卷篮</AppButton>
        <RouterLink v-if="basketSent" class="app-text-action" to="/question-assembly">前往班级组卷</RouterLink>
      </div>
      <div class="review-lesson__layout" :inert="vm.actionBusy">
        <aside class="review-lesson__modules" aria-label="讲评大纲">
          <ReviewLessonOutline :blocks="vm.outlineBlocks" :view="vm.deck.view"
            :selected-id="vm.selected?.type === 'card' ? vm.selected.id : null"
            :on-select="vm.selectEntry"
            :on-cycle-tier="vm.cycleTier" :on-arrange="vm.setArranged" :on-batch="vm.batchTier"
            :on-move="vm.moveCard" :on-part="vm.setPartIncluded" />
        </aside>
        <section class="review-lesson__editor" aria-label="题卡预览与素材">
          <details v-if="vm.selectedCard?.tier === '精讲'" :key="vm.selectedCard.id" class="review-lesson__materials">
            <summary>样本与变式</summary>
            <div class="review-lesson__pickers">
              <template v-for="item in vm.selectedCard.items" :key="item.id">
                <fieldset v-if="vm.selectedCard.kind !== 'choice' && item.parts.some(part => part.included) &&
                  (item.lesson_samples?.wrong.length || item.lesson_samples?.comparison.length)">
                  <legend>第 {{ item.label }} 题答卷</legend>
                  <details v-if="item.lesson_samples?.wrong.length">
                    <summary>错卷样本 {{ item.sample_selection.wrong.length }}/3</summary>
                    <TCheckbox v-for="sample in item.lesson_samples.wrong" :key="sample.key"
                        :checked="item.sample_selection.wrong.includes(sample.key)"
                        :disabled="item.sample_selection.wrong.length >= 3 && !item.sample_selection.wrong.includes(sample.key)"
                        @change="checked => toggleChoice(item.sample_selection.wrong, sample.key, checked)">
                      {{ sample.label }} · {{ sample.score }}/{{ sample.max }}
                    </TCheckbox>
                  </details>
                  <label v-if="item.lesson_samples?.comparison.length" class="review-lesson__comparison">
                    对照卷
                    <AppSelect v-select-input :value="item.sample_selection.comparison ?? ''" :aria-label="`第 ${item.label} 题对照卷`"
                      :options="[{ value: '', label: '不选对照卷' }, ...item.lesson_samples.comparison.map(sample => ({
                        value: sample.key, label: (sample.alternative ? '另解亮点卷' : '满分卷') + ' · ' + sample.label,
                      }))]" @change="value => { if (typeof value === 'string') item.sample_selection.comparison = value || null }" />
                  </label>
                </fieldset>
              </template>
              <fieldset v-if="vm.selectedCard.variant_candidates?.length">
                <legend>当堂变式 {{ vm.selectedCard.variant_ids.length }}/2</legend>
                <TCheckbox v-for="variant in vm.selectedCard.variant_candidates" :key="variant.id"
                    :checked="vm.selectedCard.variant_ids.includes(variant.id)"
                    :disabled="vm.selectedCard.variant_ids.length >= 2 && !vm.selectedCard.variant_ids.includes(variant.id)"
                    @change="checked => { if (vm.selectedCard) toggleChoice(vm.selectedCard.variant_ids, variant.id, checked) }">
                  <span>{{ variant.label }} · {{ variant.match }}<small v-if="variant.preview">{{ variant.preview }}</small></span>
                </TCheckbox>
              </fieldset>
              <p v-if="!vm.selectedCard.variant_candidates?.length &&
                (vm.selectedCard.kind === 'choice' ||
                  !vm.selectedCard.items.some(item => item.lesson_samples?.wrong.length || item.lesson_samples?.comparison.length))"
                class="review-lesson__muted">暂无可选答卷样本或匹配的变式题。</p>
            </div>
          </details>
          <div class="review-lesson__preview">
            <ReviewLessonPlayer v-if="cardPreview" :session-id="vm.sid" :deck="cardPreview" mode="embedded" />
            <StatePanel v-else-if="cardLoading" kind="loading" title="正在读取题卡预览" />
            <StatePanel v-else-if="cardError" kind="error" :title="cardError" retry-label="重试" @retry="previewRetry++" />
            <div v-else-if="vm.selectedBlock" class="review-lesson__block-preview">
              <h2>{{ vm.selectedBlock.block.title }}</h2>
              <AppButton v-for="card in vm.selectedBlock.cards.filter(row => row.tier !== '不讲')" :key="card.id"
                size="small" @click="vm.selectEntry('card', card.id)">第 {{ card.label }} 题</AppButton>
            </div>
            <StatePanel v-else-if="vm.selectedCard?.tier === '不讲'" compact kind="empty"
              :title="`第 ${vm.selectedCard.label} 题已设为不讲`" description="在大纲中更改讲法或勾选这道题，可恢复预览。" />
            <StatePanel v-else kind="empty" title="从讲评大纲选择题卡" />
          </div>
        </section>
      </div>
      <div v-if="vm.exportState" class="review-lesson__export-status" role="status">
        <span v-if="!vm.terminal(vm.exportState.status)">{{ vm.exportState.detail || '课件正在等待或装配' }} · {{ Math.round(vm.exportState.progress * 100) }}%</span>
        <span v-else-if="vm.exportState.status === 'succeeded'">
          {{ exportCurrent ? '当前版 HTML 已生成，可独立使用。' : '讲评稿已更新，重新导出即可下载当前课件。' }}
        </span>
        <span v-else>{{ vm.exportState.error || '本次导出已取消。讲评稿仍保留。' }}</span>
        <AppButton v-if="!vm.terminal(vm.exportState.status)" size="small" @click="vm.cancelExport">取消导出</AppButton>
        <template v-if="exportCurrent">
          <AppButton size="small" :loading="downloading" data-testid="lesson-download" @click="download">下载 HTML</AppButton>
          <a class="app-text-action" :href="vm.htmlUrl(vm.exportJob!)" target="_blank" rel="noopener">打开课件</a>
        </template>
      </div>
      <AppDialog :open="!!classroom" title="全屏预览整堂课" layout="fullscreen" @update:open="!$event && (classroom = null)">
        <ReviewLessonPlayer v-if="classroom" :session-id="vm.sid" :deck="classroom" mode="classroom" />
      </AppDialog>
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
