<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { Download, Eye } from '@lucide/vue'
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
const basketSent = ref(false)
const sectionEl = ref<HTMLElement | null>(null)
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
  handout.value = await vm.withSavedLesson(current => Promise.resolve({
    print: reviewLessonsApi.handoutUrl(current.session_id, current.class_name, current.revision),
    download: reviewLessonsApi.handoutUrl(current.session_id, current.class_name, current.revision, true),
  }))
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
    if (pending.length && !await assembly.addQuestions(pending)) throw new Error(assembly.message || '试卷篮保存失败。')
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
    vm.notice = 'HTML 已下载。可关闭阅卷系统后独立打开；本机下载副本按现有规则回收。'
  } catch (f) { vm.error = f instanceof Error ? f.message : '下载未完成，可重新导出。' }
  finally { downloading.value = false }
}
</script>

<template>
  <section ref="sectionEl" class="review-lesson" aria-label="考后讲评编排" data-testid="review-lesson-workspace">
    <header class="review-lesson__toolbar">
      <AppClassFilter :model-value="vm.cls" :classes="vm.classNames" all-value="" aria-label="讲评班级范围"
        :disabled="vm.loading || vm.creating || vm.actionBusy" @change="changeClass($event ?? '')" />
      <div v-if="vm.deck" class="app-segmented" role="group" aria-label="编排视图">
        <button v-for="view in LESSON_VIEWS" :key="view" type="button" :disabled="vm.actionBusy"
          :aria-pressed="vm.deck.view === view" @click="vm.setView(view)">{{ viewLabels[view] }}</button>
      </div>
      <span class="review-lesson__spacer" />
      <span class="review-lesson__save" :class="{ 'has-error': vm.saveError }" role="status">{{ vm.saveStatus }}</span>
      <AppButton v-if="vm.saveError" size="small" :disabled="vm.actionBusy" @click="vm.flush">重试保存</AppButton>
      <AppButton v-else-if="vm.draft" size="small" :disabled="vm.saving || vm.actionBusy || !vm.dirty" @click="vm.flush">保存</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openPreview"><Eye :size="15" />全屏预览</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openHandout">教师手持讲评单</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" :loading="vm.pendingExport" @click="vm.exportLesson"><Download :size="15" />导出 HTML 课件</AppButton>
    </header>
    <p v-if="vm.saveError || (vm.draft && vm.error)" class="review-lesson__warning app-notice" role="alert">{{ (vm.draft && vm.error) || vm.saveError }}</p>
    <p v-if="vm.notice" class="review-lesson__notice app-notice" role="status">{{ vm.notice }}</p>
    <StatePanel v-if="vm.loading" kind="loading" :title="vm.syncingScores ? '正在同步成绩' : '正在读取讲评稿'" />
    <StatePanel v-else-if="!vm.draft && vm.error" kind="error" title="讲评暂时无法读取" :description="vm.error" retry-label="重新读取" @retry="vm.load()" />
    <div v-else-if="!vm.draft" class="review-lesson__start">
      <h3>把这次考试组织成一堂讲评课</h3>
      <p>按章节、卷面顺序或反复通病安排题目，课堂先看失分和答卷，再展开讲解。</p>
      <p class="review-lesson__muted">起草、保存、课堂预览和 HTML 导出都不调用 AI。</p>
      <p v-if="vm.legacyDraft" class="review-lesson__muted">本范围有一份旧版讲评稿，已原样保留；新版讲评不读取它。</p>
      <AppButton variant="primary" :loading="vm.creating" loading-label="正在起草讲评" data-testid="lesson-create" @click="vm.create">起草本范围讲评</AppButton>
    </div>
    <template v-else-if="vm.deck">
      <div class="review-lesson__scope-summary">
        <span>{{ vm.draft.title }} · {{ vm.draft.student_count }} 名学生 · {{ vm.cardCount }} 道题卡 · 已安排 {{ vm.arrangedCount }} 道</span>
        <span v-for="(n, i) in vm.deck.data_level.notices" :key="i" class="rl-note">{{ n }}</span>
        <span class="review-lesson__spacer" />
        <span role="status">{{ vm.sourceChanged ? '成绩待同步' : '成绩已同步' }}</span>
      </div>
      <div class="review-lesson__settings" aria-label="课堂设置">
        <label><input v-model="vm.deck.settings.opening" type="checkbox" :disabled="vm.actionBusy" /> 开场考情</label>
        <label title="关闭后，本机投屏和导出课件只显示人数。">
          <input v-model="vm.deck.settings.theme_names" type="checkbox" :disabled="vm.actionBusy" /> 通病页显示人名
        </label>
        <label><input v-model="vm.deck.settings.recap" type="checkbox" :disabled="vm.actionBusy" /> 收尾复盘</label>
        <label><input v-model="vm.deck.settings.praise_names" type="checkbox"
          :disabled="vm.actionBusy || !vm.deck.settings.opening || !vm.deck.settings.theme_names" /> 开场表扬亮名</label>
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
                    <label v-for="sample in item.lesson_samples.wrong" :key="sample.key">
                      <input v-model="item.sample_selection.wrong" type="checkbox" :value="sample.key"
                        :disabled="item.sample_selection.wrong.length >= 3 && !item.sample_selection.wrong.includes(sample.key)" />
                      {{ sample.label }} · {{ sample.score }}/{{ sample.max }}
                    </label>
                  </details>
                  <label v-if="item.lesson_samples?.comparison.length" class="review-lesson__comparison">
                    对照卷
                    <select v-model="item.sample_selection.comparison">
                      <option :value="null">不选对照卷</option>
                      <option v-for="sample in item.lesson_samples.comparison" :key="sample.key" :value="sample.key">
                        {{ sample.alternative ? '另解亮点卷' : '满分卷' }} · {{ sample.label }}
                      </option>
                    </select>
                  </label>
                </fieldset>
              </template>
              <fieldset v-if="vm.selectedCard.variant_candidates?.length">
                <legend>当堂变式 {{ vm.selectedCard.variant_ids.length }}/2</legend>
                <label v-for="variant in vm.selectedCard.variant_candidates" :key="variant.id">
                  <input v-model="vm.selectedCard.variant_ids" type="checkbox" :value="variant.id"
                    :disabled="vm.selectedCard.variant_ids.length >= 2 && !vm.selectedCard.variant_ids.includes(variant.id)" />
                  <span>{{ variant.label }} · {{ variant.match }}<small v-if="variant.preview">{{ variant.preview }}</small></span>
                </label>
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
        <iframe v-if="handout" class="review-lesson__handout" :src="handout.print" title="教师手持讲评单打印预览" />
      </AppDialog>
    </template>
  </section>
</template>
