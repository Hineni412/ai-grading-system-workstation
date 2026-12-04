<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Download, Eye } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import ReviewLessonOutline from './ReviewLessonOutline.vue'
import ReviewLessonPlayer from './ReviewLessonPlayer.vue'
import { useReviewLesson, type ReviewLessonProps } from './useReviewLesson'
import { exportsApi } from '../../api/exports'
import '../../styles/review-lessons.css'

const props = defineProps<ReviewLessonProps & { studentName?: (id: number) => string | undefined }>()
const emit = defineEmits<{ changeClass: [name: string] }>()
const vm = useReviewLesson(props)
const playerRef = ref<InstanceType<typeof ReviewLessonPlayer> | null>(null)
const downloading = ref(false)
const previewFull = ref(false)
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
const showId = computed(() => vm.selected ? (vm.selected.type === 'block' ? `b:${vm.selected.id}` : `c:${vm.selected.id}`) : undefined)
function selectPreview(id: string) {
  if (id !== showId.value) vm.selectEntry(id.startsWith('c:') ? 'card' : 'block', id.slice(2))
}
watch(() => vm.structureVersion, () => playerRef.value?.refresh())
watch(() => vm.deck, () => {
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
      <p>按章节或卷面顺序安排题目，课堂逐步展示参考答案和实际错答，可导出单文件 HTML。</p>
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
      <div class="review-lesson__layout" :inert="vm.actionBusy">
        <aside class="review-lesson__modules" aria-label="讲评大纲">
          <ReviewLessonOutline :blocks="vm.outlineBlocks" :view="vm.deck.view"
            :selected-id="vm.selected?.type === 'card' ? vm.selected.id : null"
            :on-select="vm.selectEntry"
            :on-cycle-tier="vm.cycleTier" :on-arrange="vm.setArranged" :on-batch="vm.batchTier"
            :on-move="vm.moveCard" :on-part="vm.setPartIncluded" />
        </aside>
        <section class="review-lesson__editor" aria-label="课堂预览">
          <ReviewLessonPlayer ref="playerRef"
            :session-id="vm.sid" :deck="vm.deck" mode="embedded" :view="vm.deck.view"
            :student-name="props.studentName" :show-id="showId" @show="selectPreview" />
        </section>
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
        <ReviewLessonPlayer v-if="previewFull" :session-id="vm.sid" :deck="vm.deck" mode="classroom"
          :view="vm.deck.view" :student-name="props.studentName" />
      </AppDialog>
    </template>
  </section>
</template>
