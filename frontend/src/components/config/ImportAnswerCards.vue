<script setup lang="ts">
import { vContentChange } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { ChevronDown, FileImage } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { importCards, type ImportCardPage } from '../../api/score-import'
import type { StudentSummary } from '../../api/students'
import { ApiError } from '../../api/errors'
import { useConfirm } from '../../composables/useConfirm'
import { formatClassName } from '../../utils/class-label'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { emptyStudentSearch, matchesStudent, normalizeStudentSearch, type StudentSearchFilter } from '../../utils/student-search'
import TemplateRegionEditor, { type EditorState } from '../template-regions/TemplateRegionEditor.vue'
import { cardSideLabel, droppedCardFiles, isCardFile, sameCardSide, scaleCardRegions, studentCards, type CardUpload, type StudentCards } from '../../utils/import-cards'
import '../../styles/template-regions.css'
import '../../styles/import-cards.css'

const props = defineProps<{
  sessionId: number
  questionIds: string[]
  roster: StudentSummary[]
  rosterStatus: 'loading' | 'ready' | 'error'
}>()
defineEmits<{ 'retry-roster': [] }>()
const { confirm } = useConfirm()
const pages = ref<ImportCardPage[]>([])
const loading = ref(false)
const loadError = ref('')
const conflict = ref(false)
const activeOperation = ref<'save' | 'propose' | ''>('')
const busy = ref(false)
const message = ref('')
const error = ref('')
const uploadErrors = ref<string[]>([])
const pageNotices = reactive(new Map<number, string>())
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)
const addMenu = ref<HTMLDetailsElement | null>(null)
const search = ref<StudentSearchFilter<string>>(emptyStudentSearch)
const onlyPending = ref(false)
const pageIndex = ref(1)
const activeKey = ref('')
const viewedPageId = ref<number | null>(null)
const focusQuestion = ref('')
const pieceIndex = ref(0)
const viewport = ref<HTMLDivElement | null>(null)
const imageError = ref(false)
const imageLoading = ref(false)
const imageAttempt = ref(0)
const editButton = ref<InstanceType<typeof AppButton>>()
const returnButton = ref<InstanceType<typeof AppButton>>()
const cardList = ref<HTMLUListElement>()
const progress = ref<{ label: string; done: number; total: number } | null>(null)
const dragging = ref(false)
const stopped = ref(false)
const selected = ref<ImportCardPage | null>(null)
const editor = ref<EditorState>({ revision: 1, regions: [] })
const editorKey = ref(0)
const applyLayout = ref(true)
const localDrafts = reactive(new Map<number, { page: ImportCardPage; editor: EditorState; applyLayout: boolean }>())
let disposed = false
let generation = 0
const groups = computed(() => studentCards(pages.value))
const mappedStudents = computed(() => groups.value.filter(g => g.studentId).length)
const pendingCount = computed(() => groups.value.filter(g => attention(g)).length)
const searchableGroups = computed(() => {
  const identities = new Map(props.roster.map(student => [student.id, student]))
  return groups.value.filter(group => !onlyPending.value || attention(group)).map(group => {
    const identity = group.studentId === null ? undefined : identities.get(group.studentId)
    return { ...group, student_id: group.key, student_name: group.name, class_name: group.className,
      student_code: identity?.student_code, pinyin_initials: identity?.pinyin_initials, pinyin_full: identity?.pinyin_full }
  })
})
const searchStudents = computed(() => searchableGroups.value.filter(group => group.studentId !== null))
const filteredGroups = computed(() => {
  const term = normalizeStudentSearch(search.value.text)
  return searchableGroups.value.filter(group => matchesStudent(group, search.value)
    || (search.value.studentId === null && group.pages.some(page => normalizeStudentSearch(page.filename).includes(term))))
})
const pageCount = computed(() => Math.max(1, Math.ceil(filteredGroups.value.length / 12)))
const visibleGroups = computed(() => filteredGroups.value.slice((pageIndex.value - 1) * 12, pageIndex.value * 12))
const activeGroup = computed(() => visibleGroups.value.find(g => g.key === activeKey.value))
const questionPieces = computed(() => activeGroup.value?.pages.flatMap(page => page.regions
  .filter(r => r.question_id === focusQuestion.value).map(region => ({ page, region }))) ?? [])
const focusedPiece = computed(() => questionPieces.value[pieceIndex.value])
const viewedPage = computed(() => focusQuestion.value && focusedPiece.value ? focusedPiece.value.page
  : activeGroup.value?.pages.find(p => p.id === viewedPageId.value) ?? activeGroup.value?.pages[0])
const viewBox = computed(() => {
  const page = viewedPage.value
  if (!page) return { x: 0, y: 0, w: 1, h: 1 }
  const region = focusQuestion.value ? focusedPiece.value?.region : null
  if (!region) return { x: 0, y: 0, w: page.width, h: page.height }
  const x = Math.max(0, region.x - 12), y = Math.max(0, region.y - 12)
  return { x, y, w: Math.min(page.width, region.x + region.w + 12) - x,
    h: Math.min(page.height, region.y + region.h + 12) - y }
})
const sharedQuestions = computed(() => {
  const region = focusedPiece.value?.region
  return region ? viewedPage.value?.regions.filter(r => r.x === region.x && r.y === region.y
    && r.w === region.w && r.h === region.h).map(r => r.question_id.replace(/^Q/, '')).join('、') : ''
})
const options = computed(() => props.questionIds.map(value => ({ value, label: '第 ' + value.replace(/^Q/, '') + ' 题' })))
const questionSets = computed(() => new Map(groups.value.map(group => [
  group.key, new Set(group.pages.flatMap(page => page.regions.map(r => r.question_id))),
])))
const locatedQuestions = computed(() => questionSets.value.get(activeKey.value) ?? new Set<string>())
const missingQuestions = computed(() => props.questionIds.filter(qid => !locatedQuestions.value.has(qid)))
const images = computed(() => ({
  front: { url: selected.value?.image_url ?? '', width: selected.value?.width ?? 1, height: selected.value?.height ?? 1 },
  back: { url: '', width: 1, height: 1 },
}))
const peers = computed(() => selected.value ? pages.value.filter(p => p.id !== selected.value!.id
  && sameCardSide(p, selected.value!) && !localDrafts.has(p.id)) : [])
const unfinished = computed(() => pages.value.some(p => !localDrafts.has(p.id) && ((!p.student_id && p.filename_student_id) || !p.regions.length)))
function attention(group: StudentCards): string {
  if (group.pages.some(p => localDrafts.has(p.id))) return '有未保存调整'
  if (!group.studentId) return '文件名未对应学生'
  if (group.pages.some(p => pageNotices.has(p.id))) return '题框待处理'
  const named = group.pages.filter(p => p.card_side)
  if (named.length) {
    const fronts = named.filter(p => p.card_side === 'front').length
    const backs = named.filter(p => p.card_side === 'back').length
    if (!fronts || !backs) return !fronts ? '缺正面' : '缺反面'
    if (fronts > 1 || backs > 1) return '有重复正面或反面'
  }
  if (group.pages.some(p => !p.regions.length)) return '题框待识别'
  const questions = questionSets.value.get(group.key)
  if (props.questionIds.some(id => !questions?.has(id))) return '有题号未定位'
  return ''
}
function chooseStudent(group: StudentCards) {
  if (activeKey.value === group.key) return
  activeKey.value = group.key; pieceIndex.value = 0
  viewedPageId.value = group.pages[0]?.id ?? null
  if (!locatedQuestions.value.has(focusQuestion.value)) focusQuestion.value = ''
}
function chooseQuestion(qid: string) { focusQuestion.value = qid; pieceIndex.value = 0 }
function choosePage(page: ImportCardPage) { viewedPageId.value = page.id; focusQuestion.value = ''; pieceIndex.value = 0 }
function resetFilters() {
  search.value = emptyStudentSearch
  onlyPending.value = false
  pageIndex.value = 1
}
function navigateGroup(event: KeyboardEvent) {
  const target = event.target
  if (!(target instanceof HTMLButtonElement) || event.altKey || event.ctrlKey || event.metaKey) return
  const buttons = [...(event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('button:not(:disabled)')]
  const index = buttons.indexOf(target)
  if (index < 0) return
  const key = event.key
  const step = key === 'ArrowLeft' || key === 'ArrowUp' ? -1 : key === 'ArrowRight' || key === 'ArrowDown' ? 1 : 0
  if (!step && key !== 'Home' && key !== 'End') return
  event.preventDefault()
  const next = buttons[key === 'Home' ? 0 : key === 'End' ? buttons.length - 1 : (index + step + buttons.length) % buttons.length]
  next?.focus()
  next?.click()
}
function closeMenu() {
  if (!addMenu.value?.open) return
  addMenu.value.open = false
  addMenu.value.querySelector('summary')?.focus()
}
async function run(action: (sid: number) => Promise<void>, operation: 'save' | 'propose' | '' = '') {
  if (busy.value) return
  busy.value = true; stopped.value = false; error.value = ''; message.value = ''
  activeOperation.value = operation
  try { await action(props.sessionId) } catch (e) {
    const stale = e instanceof ApiError && e.code === 'diagnosis_stale'
    if (stale) conflict.value = true
    error.value = stale ? '答题卡对应已变化，本次调整未保存。请重新读取后核对。'
      : e instanceof Error ? e.message : '操作失败，请重试'
  } finally {
    busy.value = false; progress.value = null; activeOperation.value = ''
  }
}
async function prepare(sid: number) {
  // Filename matching is one saved batch; only one representative of each side needs OCR.
  const owners = pages.value.filter(p => !p.student_id && p.filename_student_id && !localDrafts.has(p.id))
    .map(p => ({ ...p, student_id: p.filename_student_id }))
  progress.value = { label: '按文件名对应学生与正反面', done: 0, total: pages.value.length }
  if (owners.length) pages.value = (await importCards.saveMany(sid, owners)).items
  const pending = pages.value.filter(p => !p.regions.length && !localDrafts.has(p.id))
  const batches: ImportCardPage[][] = []
  for (const page of pending) {
    const group = batches.find(batch => sameCardSide(batch[0]!, page))
    if (group) group.push(page)
    else batches.push([page])
  }
  let done = 0
  for (const batch of batches) {
    if (stopped.value || disposed) break
    const representative = pages.value.find(p => p.id === batch[0]!.id)!
    progress.value = { label: '识别' + cardSideLabel(representative) + '题框并复用', done, total: pending.length }
    try {
      const source = pages.value.find(p => p.regions.length && sameCardSide(p, representative))
      const proposal = source ? null : await importCards.propose(sid, representative.id)
      if (disposed) break
      const regions = source ? scaleCardRegions(source.regions, source, representative) : proposal!.regions
      if (regions.length) {
        const targets = batch.map(old => pages.value.find(p => p.id === old.id)!).map(page => ({ ...page,
          regions: scaleCardRegions(regions, representative, page) }))
        pages.value = (await importCards.saveMany(sid, targets)).items
        for (const page of targets) pageNotices.delete(page.id)
      } else for (const page of batch) pageNotices.set(page.id, '未找到题框，可在“调整对应”中补充。')
    } catch (e) {
      for (const page of batch) pageNotices.set(page.id, e instanceof Error ? e.message : '题框识别失败，请重试。')
    }
    done += batch.length
  }
  if (stopped.value) message.value = '已暂停，已保存的对应保留。'
  else if (pageNotices.size) message.value = `有 ${pageNotices.size} 张图片未能识别题框，可继续整理或手动调整。`
  else message.value = uploadErrors.value.length ? '已整理上传成功的答题卡。请重新添加上传失败的文件。'
    : '整理完成。选择学生后可按题号查看答题卡。'
}
async function upload(sid: number, incoming: CardUpload[]) {
  const accepted = incoming.filter(item => isCardFile(item.path))
  if (!accepted.length) throw new Error('没有可导入的图片或 PDF，请重新选择。')
  uploadErrors.value = []
  let done = 0
  for (const item of accepted) {
    if (stopped.value || disposed) break
    progress.value = { label: '上传答题卡', done, total: accepted.length }
    try { pages.value = (await importCards.upload(sid, item.file, item.path)).items }
    catch (e) { uploadErrors.value.push(item.path + '：' + (e instanceof Error ? e.message : '上传失败，请重新添加此文件')) }
    done++
  }
  if (stopped.value) message.value = '上传已暂停，已保存的文件保留。再次添加可继续上传。'
  else if (!disposed && uploadErrors.value.length < accepted.length) await prepare(sid)
  if (accepted.length < incoming.length) message.value += '已跳过 ' + (incoming.length - accepted.length) + ' 个非图片或 PDF 文件。'
}
function pick(kind: 'files' | 'folder') {
  closeMenu()
  if (kind === 'files') fileInput.value?.click()
  else folderInput.value?.click()
}
function onPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? []).map(file => ({ file, path: file.webkitRelativePath || file.name }))
  input.value = ''
  if (files.length) void run(sid => upload(sid, files))
}
function onDrop(event: DragEvent) {
  dragging.value = false
  if (busy.value || !event.dataTransfer) return
  const collected = droppedCardFiles(event.dataTransfer)
  void run(async sid => { progress.value = { label: '读取文件夹', done: 0, total: 1 }; await upload(sid, await collected) })
}
function editorRegions() {
  return editor.value.regions.map(r => ({ question_id: r.mapped_question_id!, x: r.x, y: r.y, w: r.w, h: r.h }))
}
function currentCardChanged() {
  const page = selected.value
  if (!page) return false
  const saved = pages.value.find(p => p.id === page.id)
  const regions = editorRegions()
  return !saved || saved.student_id !== page.student_id || saved.regions.length !== regions.length ||
    saved.regions.some((r, i) => {
      const other = regions[i]!
      return r.question_id !== other.question_id || r.x !== other.x || r.y !== other.y || r.w !== other.w || r.h !== other.h
    })
}
const hasUnsavedWork = computed(() => currentCardChanged() ||
  [...localDrafts.keys()].some(id => id !== selected.value?.id))
defineExpose({ busy, hasUnsavedWork })
function rememberDraft() {
  const page = selected.value
  if (!page) return
  if (!currentCardChanged()) {
    localDrafts.delete(page.id); return
  }
  localDrafts.set(page.id, { page: JSON.parse(JSON.stringify(page)), editor: JSON.parse(JSON.stringify(editor.value)), applyLayout: applyLayout.value })
}
function initialEditor(page: ImportCardPage): EditorState {
  return {
    revision: page.revision, regions: page.regions.map((r, i) => ({
      ...r, region_uuid: 'import-' + page.id + '-' + i, page: 'front', region_order: i + 1,
      mapped_question_id: r.question_id, mapping_status: 'manual', is_confirmed: true,
    })),
  }
}
async function edit(page: ImportCardPage) {
  editorKey.value++
  const draft = localDrafts.get(page.id)
  applyLayout.value = draft?.applyLayout ?? true
  error.value = message.value = ''
  conflict.value = false
  selected.value = JSON.parse(JSON.stringify(draft?.page ?? page))
  editor.value = draft ? JSON.parse(JSON.stringify(draft.editor)) : initialEditor(page)
  await nextTick()
  returnButton.value?.focus()
}
async function closeEditor() {
  if (busy.value || !selected.value) return
  rememberDraft()
  message.value = localDrafts.has(selected.value.id) ? '调整尚未保存，仅保留在当前页面。再次打开这张图片可继续。' : ''
  selected.value = null
  error.value = ''
  conflict.value = false
  await nextTick()
  editButton.value?.focus()
}
async function propose() {
  const page = selected.value
  if (!page) return
  await run(async sid => {
    const result = await importCards.propose(sid, page.id, false)
    if (!result.regions.length) throw new Error(result.message || '未找到题框，已保留现有调整。')
    editor.value = {
      ...initialEditor({ ...page, regions: result.regions }),
      undo_stack: [...(editor.value.undo_stack ?? []), editor.value.regions],
    }
    editorKey.value++
    message.value = (result.message || '题框已重新识别。') + '调整尚未保存，可在题框工具栏撤销。'
  }, 'propose')
}
async function save() {
  const page = selected.value
  if (!page || conflict.value || busy.value) return
  await run(async sid => {
    if (editor.value.regions.some(r => !r.mapped_question_id)) throw new Error('请给每个题框选择题号。')
    const regions = editorRegions()
    const targets = [{ ...page, regions }]
    if (applyLayout.value && regions.length) targets.push(...peers.value.map(target => ({ ...target,
      regions: scaleCardRegions(regions, page, target) })))
    pages.value = (await importCards.saveMany(sid, targets)).items
    for (const target of targets) { localDrafts.delete(target.id); pageNotices.delete(target.id) }
    activeKey.value = page.student_id ? 'student-' + page.student_id : 'page-' + page.id
    const index = filteredGroups.value.findIndex(group => group.key === activeKey.value)
    if (index >= 0) pageIndex.value = Math.floor(index / 12) + 1
    choosePage(page)
    selected.value = null
    message.value = '已保存对应。' + (targets.length > 1 ? '题框已应用到同一面的 ' + targets.length + ' 张图片。' : '')
  }, 'save')
  await nextTick()
  if (!selected.value) editButton.value?.focus()
  else if (error.value) document.getElementById('import-cards-error')?.focus()
}
async function reloadMappings() {
  if (selected.value && !await confirm({
    title: '重新读取答题卡对应？', message: '将放弃当前图片未保存的调整，重新读取已保存的学生和题框。其他图片的草稿保留。',
    confirmLabel: '放弃调整并重读', danger: true,
  })) return
  await run(async sid => {
    const result = await importCards.list(sid)
    if (selected.value) localDrafts.delete(selected.value.id)
    pages.value = result.items
    selected.value = null
    conflict.value = false
    message.value = '已重新读取答题卡对应，请核对后再调整。'
  })
  await nextTick()
  if (!selected.value) editButton.value?.focus()
}
watch([focusQuestion, viewedPageId, activeKey, pieceIndex], async () => { await nextTick(); if (viewport.value) viewport.value.scrollTop = 0 })
watch([onlyPending, search], () => {
  const index = filteredGroups.value.findIndex(group => group.key === activeKey.value)
  pageIndex.value = index < 0 ? 1 : Math.floor(index / 12) + 1
})
watch(pendingCount, count => { if (!count) onlyPending.value = false })
watch(pageCount, count => { pageIndex.value = Math.min(pageIndex.value, count) })
watch(visibleGroups, async list => {
  if (!activeGroup.value && list[0]) chooseStudent(list[0])
  await nextTick()
  const current = cardList.value?.querySelector<HTMLElement>('button[aria-pressed=true]')
  if (cardList.value && current) {
    const top = current.offsetTop
    const bottom = top + current.offsetHeight
    if (top < cardList.value.scrollTop || bottom > cardList.value.scrollTop + cardList.value.clientHeight) cardList.value.scrollTop = top
  }
})
watch([() => viewedPage.value?.image_url, imageAttempt], ([url]) => {
  imageLoading.value = !!url
  imageError.value = false
})
async function loadCards(sid: number) {
  const current = ++generation
  loading.value = true; stopped.value = false
  loadError.value = error.value = message.value = ''
  pages.value = []; selected.value = null
  localDrafts.clear(); pageNotices.clear()
  try {
    const list = await importCards.list(sid)
    if (current !== generation || disposed) return
    pages.value = list.items
    loading.value = false
    if (unfinished.value) await run(prepare)
  } catch (e) { if (current === generation) loadError.value = e instanceof Error ? e.message : '读取答题卡失败，请重试。' }
  finally { if (current === generation && !disposed) loading.value = false }
}
watch(() => props.sessionId, loadCards, { immediate: true })
onBeforeUnmount(() => { disposed = true; stopped.value = true })
</script>

<template>
  <div class="import-originals">
    <StatePanel v-if="loading" compact kind="loading" title="正在读取答题卡…" />
    <StatePanel v-else-if="loadError" compact kind="error" title="无法读取答题卡" :description="loadError"
      retry-label="重新读取答题卡" @retry="loadCards(sessionId)" />
    <FeedbackBanner v-if="error" id="import-cards-error" tabindex="-1" tone="error" :description="error"
      :action-label="conflict ? '重新读取对应' : undefined" @action="reloadMappings" />
    <FeedbackBanner v-if="message" class="import-cards-message" :tone="(pageNotices.size || uploadErrors.length) && !selected ? 'warning' : 'info'"
      :description="message" dismissible @dismiss="message = ''" />
    <details v-if="uploadErrors.length && !selected" class="import-cards-error" open>
      <summary>{{ uploadErrors.length }} 个文件上传失败，可重新添加这些文件</summary>
      <ul class="import-cards-error-details app-notice app-notice-detail" data-tone="error">
        <li v-for="item in uploadErrors" :key="item">{{ item }}</li>
      </ul>
    </details>
    <div v-if="progress" class="import-cards-progress" role="status">
      <span>{{ progress.label }} · {{ progress.done }} / {{ progress.total }}</span>
      <progress :value="progress.done" :max="progress.total" :aria-label="progress.label"></progress>
      <AppButton variant="ghost" :disabled="stopped" @click="stopped = true">{{ stopped ? '正在暂停…' : '暂停' }}</AppButton>
    </div>

    <div v-show="!selected" v-if="!loading && !loadError">
      <div class="import-cards-drop" :class="{ 'is-dragging': dragging }" :aria-busy="busy"
        @dragover.prevent="dragging = !busy" @dragleave.self="dragging = false" @drop.prevent="onDrop">
        <FileImage :size="22" aria-hidden="true" />
        <div class="import-cards-drop-copy">
          <strong>拖入文件夹、图片或 PDF</strong>
          <p>文件名用姓名或学号，(1) 为正面，(2) 为反面。重复文件自动跳过。</p>
          <p>上传后自动整理并保存对应，不改变成绩。</p>
        </div>
        <details ref="addMenu" class="import-cards-add" @keydown.esc.stop.prevent="closeMenu">
          <summary :aria-disabled="busy" @click="busy && $event.preventDefault()">
            <ChevronDown :size="15" aria-hidden="true" />添加答题卡
          </summary>
          <div class="import-cards-add-options">
            <AppButton variant="secondary" :disabled="busy" @click="pick('folder')">选择文件夹</AppButton>
            <AppButton variant="secondary" :disabled="busy" @click="pick('files')">选择图片或 PDF</AppButton>
          </div>
        </details>
        <input ref="fileInput" type="file" aria-label="添加答题卡文件" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp" multiple hidden @change="onPicked">
        <input ref="folderInput" type="file" aria-label="添加答题卡文件夹" webkitdirectory multiple hidden @change="onPicked">
      </div>
      <template v-if="pages.length">
        <div class="import-cards-summary">
          <p><strong>已上传 {{ pages.length }} 张图片</strong><span v-if="mappedStudents"> · 已对应 {{ mappedStudents }} 名学生</span><span v-if="pendingCount"> · {{ pendingCount }} 份待处理</span></p>
          <AppButton v-if="unfinished" variant="secondary" size="small" :disabled="busy" @click="run(prepare)">继续整理</AppButton>
        </div>
        <div class="import-cards-browser">
          <aside class="import-cards-students" aria-label="学生答题卡列表">
            <div class="import-cards-search">
              <label for="import-cards-student-search">查找学生或文件</label>
              <StudentSearchInput v-if="!selected" v-model="search" input-id="import-cards-student-search" label="查找学生答题卡"
                placeholder="姓名、学号、班级、拼音或文件名" :students="searchStudents" :loading="rosterStatus === 'loading'" />
            </div>
            <TCheckbox v-if="pendingCount" class="import-cards-pending-filter" v-model="onlyPending">只看待处理（{{ pendingCount }}）</TCheckbox>
            <ul ref="cardList" v-content-change="pageIndex" class="import-cards-student-list" @keydown="navigateGroup">
              <li v-for="group in visibleGroups" :key="group.key">
                <button class="app-choice-mark" type="button" :aria-pressed="activeKey === group.key" :tabindex="activeKey === group.key ? 0 : -1" @click="chooseStudent(group)">
                  <strong>{{ group.name }}<small v-if="group.className">{{ formatClassName(group.className) }}</small></strong>
                  <span v-if="!group.studentId">{{ group.pages[0]?.filename }}</span>
                  <span :class="{ 'is-pending': attention(group) }">{{ attention(group) || ((group.pages.some(p => p.card_side) ? '正反面已对应' : group.pages.length + ' 页已对应') + ' · ' + questionSets.get(group.key)?.size + ' 题') }}</span>
                </button>
              </li>
            </ul>
            <nav v-if="pageCount > 1" class="import-cards-pagination" aria-label="学生答题卡分页">
              <AppButton size="small" :disabled="pageIndex === 1" @click="pageIndex--">上一页</AppButton>
              <span>{{ pageIndex }} / {{ pageCount }}</span>
              <AppButton size="small" :disabled="pageIndex === pageCount" @click="pageIndex++">下一页</AppButton>
            </nav>
          </aside>
          <div v-if="activeGroup && viewedPage" class="import-card-reader">
            <div class="import-card-reader-head">
              <div><h3>{{ activeGroup.name }}</h3>
                <span v-if="activeGroup.className" class="import-cards-state">{{ formatClassName(activeGroup.className) }}</span>
                <span v-if="attention(activeGroup)" class="import-cards-state is-pending">{{ attention(activeGroup) }}</span>
              </div>
              <FeedbackBanner v-if="pageNotices.has(viewedPage.id)" tone="warning" :description="pageNotices.get(viewedPage.id)" />
              <AppButton ref="editButton" size="small" :disabled="busy" @click="edit(viewedPage)">{{ localDrafts.has(viewedPage.id) ? '继续调整' : '调整对应' }}</AppButton>
            </div>
            <div class="import-card-sides app-segmented" role="group" aria-label="答题卡页面" @keydown="navigateGroup">
              <button v-for="(page, index) in activeGroup.pages" :key="page.id" type="button"
                :aria-pressed="viewedPage.id === page.id" :tabindex="viewedPage.id === page.id ? 0 : -1" @click="choosePage(page)">{{ cardSideLabel(page) }}<span v-if="activeGroup.pages.filter(p => p.card_side === page.card_side).length > 1"> · {{ index + 1 }}</span><span v-if="localDrafts.has(page.id)"> · 未保存</span></button>
            </div>
            <AppButton v-if="focusQuestion" size="small" variant="ghost" @click="choosePage(viewedPage)">查看整页</AppButton>
            <span class="import-cards-state">{{ focusQuestion ? '第 ' + focusQuestion.replace(/^Q/, '') + ' 题' : '整页' }}</span>
            <div v-if="questionIds.length" class="import-card-questions" role="group" aria-label="按题号查看答题卡" @keydown="navigateGroup">
              <span>题号</span><button v-for="qid in questionIds" :key="qid" type="button" :aria-label="'第 ' + qid.replace(/^Q/, '') + ' 题'"
                :disabled="!locatedQuestions.has(qid)" :tabindex="(focusQuestion || questionIds.find(id => locatedQuestions.has(id))) === qid ? 0 : -1"
                :aria-pressed="focusQuestion === qid" @click="chooseQuestion(qid)">{{ qid.replace(/^Q/, '') }}</button>
              <span v-if="missingQuestions.length">灰色题号尚未定位</span>
            </div>
            <p v-else class="import-cards-hint">成绩表预览后可按题号查看。当前可查看整页。</p>
            <p v-if="focusQuestion && sharedQuestions?.includes('、')" class="import-cards-hint">第 {{ sharedQuestions }} 题共用此答题框。</p>
            <div v-if="questionPieces.length > 1" class="import-card-pieces app-segmented" role="group" aria-label="此题的多个题框" @keydown="navigateGroup">
              <button v-for="(piece, index) in questionPieces" :key="index" type="button" :aria-pressed="pieceIndex === index" @click="pieceIndex = index">{{ cardSideLabel(piece.page) }} · 题框 {{ index + 1 }}</button>
            </div>
            <div ref="viewport" class="import-card-viewport" :aria-busy="imageLoading">
              <StatePanel v-if="imageError" compact kind="error" title="答题卡图片读取失败" retry-label="重新读取图片" @retry="imageAttempt++" />
              <p v-if="imageLoading" role="status" class="import-cards-hint">正在读取答题卡图片…</p>
              <svg v-if="!imageError" :key="viewedPage.id + '-' + imageAttempt" role="img" :aria-label="activeGroup.name + ' · ' + cardSideLabel(viewedPage) + (focusQuestion ? ' · 第 ' + focusQuestion.replace(/^Q/, '') + ' 题' : ' · 整页')"
                :viewBox="[viewBox.x, viewBox.y, viewBox.w, viewBox.h].join(' ')" :width="viewBox.w" :height="viewBox.h">
                <image :href="viewedPage.image_url" :width="viewedPage.width" :height="viewedPage.height"
                  @load="imageLoading = false" @error="imageLoading = false; imageError = true" />
              </svg>
            </div>
            <p class="import-cards-filename">{{ viewedPage.filename }}</p>
          </div>
          <StatePanel v-else compact kind="empty" title="没有符合条件的答题卡" description="请更换搜索词，或清除搜索和待处理筛选。">
            <template #actions><AppButton size="small" @click="resetFilters">清除筛选</AppButton></template>
          </StatePanel>
        </div>
      </template>
    </div>

    <div v-if="selected" class="import-card-editor">
      <div class="import-card-editor-head">
        <AppButton ref="returnButton" variant="ghost" size="small" :disabled="busy" @click="closeEditor">返回查看</AppButton>
        <div><strong>调整{{ cardSideLabel(selected) }}对应</strong><span>{{ selected.filename }}</span></div>
        <span class="import-cards-state">返回时暂存本页，离开页面前请保存调整。</span>
        <FeedbackBanner v-if="rosterStatus === 'error'" tone="error" description="学生名册读取失败。"
          action-label="重读名册" @action="$emit('retry-roster')" />
      </div>
      <fieldset class="import-card-owner" :disabled="busy">
        <legend>这张图片的学生</legend>
        <StudentMatchSelect :disabled="busy || rosterStatus !== 'ready'" :model-value="selected.student_id ?? undefined" :students="roster" aria-label="这张图片的学生"
          @update:model-value="selected.student_id = $event ?? null" />
        <AppButton :disabled="busy || conflict" :loading="activeOperation === 'propose'" loading-label="正在识别题框" @click="propose">重新识别题框</AppButton>
      </fieldset>
      <div class="import-card-save">
        <TCheckbox v-if="peers.length && editor.regions.length" v-model="applyLayout" :disabled="busy">题框调整应用到同一面的 {{ peers.length + 1 }} 张图片，各图片保留原来的学生对应</TCheckbox>
        <p v-else>只保存当前图片的学生和题框对应。</p>
        <AppButton variant="primary" :disabled="busy || conflict" :loading="activeOperation === 'save'" loading-label="正在保存对应" @click="save">保存调整</AppButton>
      </div>
      <TemplateRegionEditor class="template-regions-view" :key="editorKey" v-model="editor" :images="images" :manual-question-options="options"
        :automatic-candidates="questionIds" :issues="[]" :read-only="busy" :finish-disabled="conflict" :single-page="true" @finish="save" @exit="closeEditor" />
    </div>
  </div>
</template>
