<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft, Download, Eye, RefreshCw } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import TSelect from '../design-system/AppSelect.vue'
import ReviewLessonOutline from './ReviewLessonOutline.vue'
import ReviewLessonPlayer from './ReviewLessonPlayer.vue'
import ReviewLessonMaterials from './ReviewLessonMaterials.vue'
import ReviewLessonFocusDialog from './ReviewLessonFocusDialog.vue'
import { useReviewLesson, type ReviewLessonProps } from './useReviewLesson'
import { exportsApi } from '../../api/exports'
import { vSelectInput } from '../../lib/utils'
import '../../styles/review-lessons.css'

const props = defineProps<ReviewLessonProps>()
const emit = defineEmits<{ close: []; changeClass: [name: string] }>()
const vm = useReviewLesson(props)
const playerRef = ref<InstanceType<typeof ReviewLessonPlayer> | null>(null)
const restoreConfirm = ref(false), downloading = ref(false), showMaterials = ref(true)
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
async function close() { if (await vm.flush()) emit('close') }
async function changeClass(name: string) { if (await vm.flush()) emit('changeClass', name) }
async function openPreview() { await vm.ensureContents(); previewFull.value = true }
const previewFull = ref(false)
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
      <AppButton size="small" @click="close"><ArrowLeft :size="15" />返回试题诊断</AppButton>
      <h2>编排讲评</h2>
      <label class="review-lesson__scope">班级<TSelect v-select-input :model-value="vm.cls" aria-label="讲评班级范围" :options="vm.classOptions" :disabled="vm.loading || vm.creating || vm.saving" @change="changeClass(String($event ?? ''))" /></label>
      <div v-if="vm.deck" class="app-segmented" role="group" aria-label="编排视图">
        <button type="button" :aria-pressed="vm.deck.view === 'chapter'" @click="vm.deck.view = 'chapter'; vm.structureVersion++">按章</button>
        <button type="button" :aria-pressed="vm.deck.view === 'paper'" @click="vm.deck.view = 'paper'; vm.structureVersion++">卷面顺序</button>
      </div>
      <AppButton v-if="vm.deck" size="small" :variant="showMaterials ? 'primary' : 'ghost'" @click="showMaterials = !showMaterials">素材栏</AppButton>
      <AppButton v-if="vm.deck" size="small" :variant="vm.editText ? 'primary' : 'ghost'" @click="vm.editText = !vm.editText">编辑文字</AppButton>
      <span class="review-lesson__spacer" />
      <span class="review-lesson__save" :class="{ 'has-error': vm.saveError }" role="status">{{ vm.saveStatus }}</span>
      <AppButton v-if="vm.saveError" size="small" @click="vm.flush">重试保存</AppButton>
      <AppButton v-else-if="vm.draft" size="small" :disabled="vm.saving || !vm.dirty" @click="vm.flush">保存</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount" @click="openPreview"><Eye :size="15" />全屏预览</AppButton>
      <AppButton v-if="vm.draft" size="small" :disabled="!vm.arrangedCount || vm.sourceChanged || vm.pendingExport" :loading="vm.pendingExport" @click="vm.exportLesson"><Download :size="15" />导出 HTML 课件</AppButton>
    </header>
    <p v-if="vm.error || vm.saveError" class="review-lesson__warning" role="alert">{{ vm.error || vm.saveError }}</p>
    <p v-if="vm.notice" class="review-lesson__notice" role="status">{{ vm.notice }}</p>
    <StatePanel v-if="vm.loading" kind="loading" title="正在读取已保存讲评" description="不会重新评分或请求 AI。" />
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
        <AppButton v-if="vm.restoreAvailable" size="small" variant="ghost" @click="restoreConfirm = true">恢复更新前稿件</AppButton>
        <AppButton size="small" variant="ghost" :loading="vm.refreshing" @click="vm.previewRefresh"><RefreshCw :size="14" />预览来源更新</AppButton>
      </div>
      <p v-if="vm.sourceChanged" class="review-lesson__warning">成绩、错因或题库来源已变化。当前讲评稿仍保留；请预览更新后处理受影响的资料。</p>
      <div ref="layoutEl" class="review-lesson__layout" :class="{ 'no-materials': !showMaterials }">
        <aside class="review-lesson__modules" aria-label="讲评大纲">
          <ReviewLessonOutline :deck="vm.deck" :selected-id="vm.selected?.type === 'card' ? vm.selected.id : null"
            :on-select="(t, id) => { vm.selected = { type: t, id }; if (t === 'card') vm.loadContent(id) }"
            :on-cycle-tier="vm.cycleTier" :on-arrange="vm.setArranged" :on-batch="vm.batchTier"
            :on-move="vm.moveCard" :on-part="vm.setPartIncluded" />
        </aside>
        <section class="review-lesson__editor" aria-label="课堂预览">
          <ReviewLessonPlayer v-if="vm.selected" ref="playerRef"
            :session-id="vm.sid" :deck="vm.deck" mode="embedded" :view="vm.deck.view"
            :editable="vm.editText" :show-id="showId" />
        </section>
        <aside v-if="showMaterials" class="review-lesson__samples" aria-label="错因卡与原卷素材">
          <ReviewLessonMaterials :card="selectedCard"
            :on-error-included="vm.setErrorIncluded" :on-default-sample="vm.setDefaultSample"
            :on-focus="openFocus" :on-remove-added="vm.removeAdded" :on-add-pool="vm.addPoolCard" />
        </aside>
      </div>
      <div v-if="vm.exportState" class="review-lesson__export-status" role="status">
        <span v-if="!vm.terminal(vm.exportState.status)">{{ vm.exportState.detail || '课件正在等待或装配' }} · {{ Math.round(vm.exportState.progress * 100) }}%</span>
        <span v-else-if="vm.exportState.status === 'succeeded'">第 {{ vm.exportState.result.revision }} 版 HTML 已生成，可独立使用。</span>
        <span v-else>{{ vm.exportState.error || '本次导出已取消。讲评稿仍保留。' }}</span>
        <AppButton v-if="!vm.terminal(vm.exportState.status)" size="small" @click="vm.cancelExport">取消导出</AppButton>
        <template v-if="vm.exportState.status === 'succeeded'">
          <AppButton size="small" :loading="downloading" data-testid="lesson-download" @click="download">下载 HTML</AppButton>
          <a class="app-button app-button--small app-button--ghost" :href="vm.htmlUrl(vm.exportJob!)" target="_blank" rel="noopener">打开课件</a>
        </template>
      </div>
      <AppDialog :open="vm.refresh !== null" title="核对来源更新" :dismissible="!vm.refreshing" @update:open="!$event && (vm.refresh = null)">
        <template v-if="vm.refresh">
          <p v-if="vm.refresh.unchanged">来源没有变化，当前稿件无需更新。</p>
          <template v-else>
            <p>当前 {{ vm.refresh.cards_before }} 道题卡，更新后 {{ vm.refresh.cards_after }} 道。</p>
            <p>分档、安排、顺序和讲解文字会保留；错因卡与原卷选择按新来源重置，原有 {{ vm.refresh.errors_to_review }} 处需要重新核对。更新前稿件会保留，可恢复。</p>
          </template>
          <div class="review-lesson__row"><AppButton :disabled="vm.refreshing" @click="vm.refresh = null">保留当前稿件</AppButton><AppButton v-if="!vm.refresh.unchanged" variant="primary" :loading="vm.refreshing" @click="vm.applyRefresh">更新来源</AppButton></div>
        </template>
      </AppDialog>
      <AppDialog :open="restoreConfirm" title="恢复来源更新前的讲评稿" :dismissible="!vm.refreshing" @update:open="restoreConfirm = $event">
        <p>将恢复本考试、当前班级范围在最近一次来源更新前的题卡、文字和错因卡选择。当前稿件会另存保留。</p>
        <p>这只恢复讲评稿，不恢复或修改考试成绩与原卷文件。</p>
        <div class="review-lesson__row"><AppButton @click="restoreConfirm = false">取消</AppButton><AppButton variant="primary" :loading="vm.refreshing" @click="async () => { await vm.restoreBeforeRefresh(); restoreConfirm = false }">确认恢复稿件</AppButton></div>
      </AppDialog>
      <AppDialog :open="previewFull" title="全屏预览整堂课" layout="fullscreen" @update:open="previewFull = $event">
        <ReviewLessonPlayer v-if="previewFull" :session-id="vm.sid" :deck="vm.deck" mode="classroom" :view="vm.deck.view" />
      </AppDialog>
      <ReviewLessonFocusDialog :open="focus !== null" :src="focus?.src ?? ''" :label="focus?.label ?? ''" :focus="focusRect"
        @update:open="!$event && (focus = null)" @save="r => focus && vm.setFocus(focus.itemId, focus.errorId, r)" />
    </template>
  </section>
</template>
