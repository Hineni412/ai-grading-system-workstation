<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Download, Eye } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import ReviewLessonOutline from './ReviewLessonOutline.vue'
import ReviewLessonPlayer from './ReviewLessonPlayer.vue'
import ReviewLessonMaterials from './ReviewLessonMaterials.vue'
import ReviewLessonFocusDialog from './ReviewLessonFocusDialog.vue'
import { useReviewLesson, type ReviewLessonProps } from './useReviewLesson'
import { exportsApi } from '../../api/exports'
import '../../styles/review-lessons.css'

const props = defineProps<ReviewLessonProps>()
const emit = defineEmits<{ changeClass: [name: string] }>()
const vm = useReviewLesson(props)
const playerRef = ref<InstanceType<typeof ReviewLessonPlayer> | null>(null)
const downloading = ref(false), showMaterials = ref(true)
const previewFull = ref(false)
const sectionEl = ref<HTMLElement | null>(null)
const layoutEl = ref<HTMLElement | null>(null)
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
  el.style.setProperty('--rl-height', `${Math.max(420, Math.floor(scroller.clientHeight - top - below))}px`)
}
let resizeObserver: ResizeObserver | null = null
onMounted(() => {
  measureHeight()
  window.addEventListener('resize', measureHeight)
  const scroller = sectionEl.value?.closest<HTMLElement>('.main-workspace')
  if (scroller && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => measureHeight())
    resizeObserver.observe(scroller)
  }
})
onBeforeUnmount(() => { window.removeEventListener('resize', measureHeight); resizeObserver?.disconnect() })
const focus = ref<{ itemId: string; errorId: string; src: string; label: string } | null>(null)
const selectedCard = computed(() => vm.selected?.type === 'card' ? vm.card(vm.selected.id) : null)
const showId = computed(() => vm.selected ? (vm.selected.type === 'block' ? `b:${vm.selected.id}` : `c:${vm.selected.id}`) : undefined)
watch(() => vm.structureVersion, () => playerRef.value?.refresh())
watch(() => vm.deck, () => {
  focus.value = null
  previewFull.value = false
})
async function changeClass(name: string) { if (await vm.flush()) emit('changeClass', name) }
async function openPreview() { if (await vm.ensureContents()) previewFull.value = true }
async function download() {
  if (!vm.exportJob) return
  downloading.value = true; vm.error = ''
  try {
    const result = await exportsApi.downloadJobFile(vm.exportJob), url = URL.createObjectURL(result.blob)
    const link = document.createElement('a'); link.href = url; link.download = result.filename; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    vm.notice = 'HTML 已下载。可关闭阅卷系统后独立打开；本机下载副本按现有规则回收。'
  } catch (f) { vm.error = f instanceof Error ? f.message : '下载未完成，可重新导出。' }
  finally { downloading.value = false }
}
function openFocus(itemId: string, errorId: string, sample: { key: string; label: string; crop: string | null }) {
  if (!sample.crop) return
  focus.value = { itemId, errorId, src: sample.crop, label: sample.label }
}
const focusRect = computed(() => {
  if (!focus.value) return null
  for (const c of Object.values(vm.deck?.cards ?? {})) for (const i of c.items)
    for (const e of vm.itemErrorCards(i)) if (e.id === focus.value!.errorId) return e.focus
  return null
})
</script>

<template>
  <section ref="sectionEl" class="review-lesson" aria-label="考后讲评编排" data-testid="review-lesson-workspace">
    <header class="review-lesson__toolbar">
      <AppClassFilter :model-value="vm.cls" :classes="vm.classNames" all-value="" aria-label="讲评班级范围"
        :disabled="vm.loading || vm.creating || vm.actionBusy" @change="changeClass($event ?? '')" />
      <div v-if="vm.deck" class="app-segmented" role="group" aria-label="编排视图">
        <button type="button" :disabled="vm.actionBusy" :aria-pressed="vm.deck.view === 'chapter'" @click="vm.deck.view = 'chapter'; vm.structureVersion++">按章</button>
        <button type="button" :disabled="vm.actionBusy" :aria-pressed="vm.deck.view === 'paper'" @click="vm.deck.view = 'paper'; vm.structureVersion++">卷面顺序</button>
      </div>
      <AppButton :aria-expanded="showMaterials" v-if="vm.deck" size="small" variant="disclosure" @click="showMaterials = !showMaterials">素材栏</AppButton>
      <AppButton :aria-pressed="vm.editText" v-if="vm.deck" size="small" :variant="vm.editText ? 'primary' : 'secondary'" @click="vm.editText = !vm.editText">编辑文字</AppButton>
      <span class="review-lesson__spacer" />
      <span class="review-lesson__save" :class="{ 'has-error': vm.saveError }" role="status">{{ vm.saveStatus }}</span>
      <AppButton v-if="vm.saveError" size="small" :disabled="vm.actionBusy" @click="vm.flush">重试保存</AppButton>
      <AppButton v-else-if="vm.draft" size="small" :disabled="vm.saving || vm.actionBusy || !vm.dirty" @click="vm.flush">保存</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" @click="openPreview"><Eye :size="15" />全屏预览</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.actionBusy" :loading="vm.pendingExport" @click="vm.exportLesson"><Download :size="15" />导出 HTML 课件</AppButton>
    </header>
    <p v-if="vm.saveError || (vm.draft && vm.error)" class="review-lesson__warning app-notice" role="alert">{{ (vm.draft && vm.error) || vm.saveError }}</p>
    <p v-if="vm.contentError" class="review-lesson__warning app-notice" role="alert">{{ vm.contentError }}</p>
    <p v-if="vm.notice" class="review-lesson__notice app-notice" role="status">{{ vm.notice }}</p>
    <StatePanel v-if="vm.loading" kind="loading" :title="vm.syncingScores ? '正在同步成绩' : '正在读取讲评稿'" />
    <StatePanel v-else-if="!vm.draft && vm.error" kind="error" title="讲评暂时无法读取" :description="vm.error" retry-label="重新读取" @retry="vm.load()" />
    <div v-else-if="!vm.draft" class="review-lesson__start">
      <h3>把这次考试组织成一堂讲评课</h3>
      <p>按得分率分档题卡，逐步编排讲解与错因卡，课堂逐步揭晓，可导出单文件 HTML。</p>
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
      <p v-if="vm.sampleReview.length" class="review-lesson__warning app-notice" role="status">
        第 {{ vm.sampleReview.join('、') }} 题有错因卡或原卷样本需要核对。
      </p>
      <div ref="layoutEl" class="review-lesson__layout" :class="{ 'no-materials': !showMaterials }" :inert="vm.actionBusy">
        <aside class="review-lesson__modules" aria-label="讲评大纲">
          <ReviewLessonOutline :deck="vm.deck" :selected-id="vm.selected?.type === 'card' ? vm.selected.id : null"
            :on-select="vm.selectEntry"
            :on-cycle-tier="vm.cycleTier" :on-arrange="vm.setArranged" :on-batch="vm.batchTier"
            :on-move="vm.moveCard" :on-part="vm.setPartIncluded" />
        </aside>
        <section class="review-lesson__editor" aria-label="课堂预览">
          <ReviewLessonPlayer v-if="vm.selected" ref="playerRef"
            :session-id="vm.sid" :deck="vm.deck" mode="embedded" :view="vm.deck.view"
            :editable="vm.editText && !vm.actionBusy" :show-id="showId" />
        </section>
        <Transition name="fx-disclosure-popover">
          <aside v-if="showMaterials" class="review-lesson__samples" aria-label="错因卡与原卷素材">
            <ReviewLessonMaterials :card="selectedCard"
              :on-error-included="vm.setErrorIncluded" :on-default-sample="vm.setDefaultSample"
              :on-focus="openFocus" :on-remove-added="vm.removeAdded" :on-add-pool="vm.addPoolCard" />
          </aside>
        </Transition>
      </div>
      <div v-if="vm.exportState" class="review-lesson__export-status" role="status">
        <span v-if="!vm.terminal(vm.exportState.status)">{{ vm.exportState.detail || '课件正在等待或装配' }} · {{ Math.round(vm.exportState.progress * 100) }}%</span>
        <span v-else-if="vm.exportState.status === 'succeeded'">第 {{ vm.exportState.result.revision }} 版 HTML 已生成，可独立使用。</span>
        <span v-else>{{ vm.exportState.error || '本次导出已取消。讲评稿仍保留。' }}</span>
        <AppButton v-if="!vm.terminal(vm.exportState.status)" size="small" @click="vm.cancelExport">取消导出</AppButton>
        <template v-if="vm.exportState.status === 'succeeded'">
          <AppButton size="small" :loading="downloading" data-testid="lesson-download" @click="download">下载 HTML</AppButton>
          <a class="app-text-action" :href="vm.htmlUrl(vm.exportJob!)" target="_blank" rel="noopener">打开课件</a>
        </template>
      </div>
      <AppDialog :open="previewFull" title="全屏预览整堂课" layout="fullscreen" @update:open="previewFull = $event">
        <ReviewLessonPlayer v-if="previewFull" :session-id="vm.sid" :deck="vm.deck" mode="classroom" :view="vm.deck.view" />
      </AppDialog>
      <ReviewLessonFocusDialog :open="focus !== null" :src="focus?.src ?? ''" :label="focus?.label ?? ''" :focus="focusRect"
        @update:open="!$event && (focus = null)" @save="r => focus && vm.setFocus(focus.itemId, focus.errorId, r)" />
    </template>
  </section>
</template>
