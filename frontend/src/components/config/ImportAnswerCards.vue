<script setup lang="ts">
import { vContentChange } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { importCards, type ImportCardPage } from '../../api/score-import'
import { fetchStudents, type StudentSummary } from '../../api/students'
import AppButton from '../design-system/AppButton.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { emptyStudentSearch, matchesStudent, normalizeStudentSearch, type StudentSearchFilter } from '../../utils/student-search'
import TemplateRegionEditor, { type EditorState } from '../template-regions/TemplateRegionEditor.vue'
import { cardSideLabel, droppedCardFiles, isCardFile, sameCardSide, scaleCardRegions, studentCards, type CardUpload, type StudentCards } from '../../utils/import-cards'
import '../../styles/template-regions.css'
import '../../styles/import-cards.css'

const props = defineProps<{ sessionId: number; questionIds: string[] }>()
const pages = ref<ImportCardPage[]>([])
const roster = ref<StudentSummary[]>([])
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
const progress = ref<{ label: string; done: number; total: number } | null>(null)
const dragging = ref(false)
const stopped = ref(false)
const selected = ref<ImportCardPage | null>(null)
const editor = ref<EditorState>({ revision: 1, regions: [] })
const editorKey = ref(0)
const applyLayout = ref(true)
const localDrafts = reactive(new Map<number, { page: ImportCardPage; editor: EditorState }>())
let disposed = false
let generation = 0
const groups = computed(() => studentCards(pages.value))
const mappedStudents = computed(() => groups.value.filter(g => g.studentId).length)
const pendingCount = computed(() => groups.value.filter(g => attention(g)).length)
const searchableGroups = computed(() => {
  const identities = new Map(roster.value.map(student => [student.id, student]))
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
const activeGroup = computed(() => groups.value.find(g => g.key === activeKey.value))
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
const images = computed(() => ({
  front: { url: selected.value?.image_url ?? '', width: selected.value?.width ?? 1, height: selected.value?.height ?? 1 },
  back: { url: '', width: 1, height: 1 },
}))
const peers = computed(() => selected.value ? pages.value.filter(p => p.id !== selected.value!.id
  && sameCardSide(p, selected.value!) && !localDrafts.has(p.id)) : [])
const unfinished = computed(() => pages.value.some(p => (!p.student_id && p.filename_student_id) || !p.regions.length))
function questionCount(group: StudentCards) { return new Set(group.pages.flatMap(p => p.regions.map(r => r.question_id))).size }
function attention(group: StudentCards): string {
  if (!group.studentId) return '文件名未对应学生'
  if (group.pages.some(p => localDrafts.has(p.id))) return '有未保存调整'
  if (group.pages.some(p => pageNotices.has(p.id))) return '题框待处理'
  const named = group.pages.filter(p => p.card_side)
  if (named.length) {
    const fronts = named.filter(p => p.card_side === 'front').length
    const backs = named.filter(p => p.card_side === 'back').length
    if (!fronts || !backs) return !fronts ? '缺正面' : '缺反面'
    if (fronts > 1 || backs > 1) return '有重复正面或反面'
  }
  if (group.pages.some(p => !p.regions.length)) return '题框待识别'
  if (questionCount(group) < props.questionIds.length) return '有题号未定位'
  return ''
}
function hasQuestion(qid: string) { return activeGroup.value?.pages.some(p => p.regions.some(r => r.question_id === qid)) }
function chooseStudent(group: StudentCards) {
  activeKey.value = group.key; pieceIndex.value = 0
  viewedPageId.value = group.pages[0]?.id ?? null
  if (!hasQuestion(focusQuestion.value)) focusQuestion.value = ''
}
function chooseQuestion(qid: string) { focusQuestion.value = qid; pieceIndex.value = 0 }
function choosePage(page: ImportCardPage) { viewedPageId.value = page.id; focusQuestion.value = ''; pieceIndex.value = 0 }
async function run(action: (sid: number) => Promise<void>) {
  if (busy.value) return
  busy.value = true; stopped.value = false; error.value = ''
  try { await action(props.sessionId) } catch (e) { error.value = e instanceof Error ? e.message : '操作失败，请重试' }
  finally { busy.value = false; progress.value = null }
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
  message.value = stopped.value ? '已暂停，已保存的对应保留。' : '整理完成。选择学生，再点题号即可查看答题卡。'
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
  if (!stopped.value && !disposed) await prepare(sid)
  else message.value = '上传已暂停，已保存的文件保留。'
  if (accepted.length < incoming.length) message.value += '已跳过 ' + (incoming.length - accepted.length) + ' 个非图片或 PDF 文件。'
}
function pick(kind: 'files' | 'folder') {
  if (addMenu.value) addMenu.value.open = false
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
function rememberDraft() {
  const page = selected.value
  if (!page) return
  const saved = pages.value.find(p => p.id === page.id)
  if (saved?.student_id === page.student_id && JSON.stringify(saved.regions) === JSON.stringify(editorRegions())) {
    localDrafts.delete(page.id); return
  }
  localDrafts.set(page.id, { page: JSON.parse(JSON.stringify(page)), editor: JSON.parse(JSON.stringify(editor.value)) })
}
function edit(page: ImportCardPage, restore = true) {
  editorKey.value++
  applyLayout.value = true
  const draft = restore ? localDrafts.get(page.id) : null
  selected.value = JSON.parse(JSON.stringify(draft?.page ?? page))
  editor.value = draft ? JSON.parse(JSON.stringify(draft.editor)) : {
    revision: page.revision, regions: page.regions.map((r, i) => ({
      ...r, region_uuid: 'import-' + page.id + '-' + i, page: 'front', region_order: i + 1,
      mapped_question_id: r.question_id, mapping_status: 'manual', is_confirmed: true,
    })),
  }
}
function closeEditor() { rememberDraft(); selected.value = null }
async function propose() {
  const page = selected.value
  if (!page) return
  await run(async sid => {
    const result = await importCards.propose(sid, page.id, false)
    edit({ ...page, regions: result.regions }, false)
    message.value = result.message || '题框已重新识别，检查后保存。'
  })
}
async function save() {
  const page = selected.value
  if (!page) return
  await run(async sid => {
    if (editor.value.regions.some(r => !r.mapped_question_id)) throw new Error('请给每个题框选择题号。')
    const regions = editorRegions()
    const targets = [{ ...page, regions }]
    if (applyLayout.value && regions.length) targets.push(...peers.value.map(target => ({ ...target,
      regions: scaleCardRegions(regions, page, target) })))
    pages.value = (await importCards.saveMany(sid, targets)).items
    for (const target of targets) { localDrafts.delete(target.id); pageNotices.delete(target.id) }
    activeKey.value = page.student_id ? 'student-' + page.student_id : 'page-' + page.id
    choosePage(page)
    selected.value = null
    message.value = '已保存对应。' + (targets.length > 1 ? '题框已应用到同一面的 ' + targets.length + ' 张图片。' : '')
  })
}
watch([focusQuestion, viewedPageId, activeKey, pieceIndex], async () => { await nextTick(); if (viewport.value) viewport.value.scrollTop = 0 })
watch([onlyPending, search], () => { pageIndex.value = 1 })
watch(pageCount, count => { pageIndex.value = Math.min(pageIndex.value, count) })
watch(groups, list => { if (!list.some(g => g.key === activeKey.value) && list[0]) chooseStudent(list[0]) })
watch(() => props.sessionId, async sid => {
  const current = ++generation
  busy.value = true; stopped.value = false
  pages.value = []; roster.value = []; selected.value = null
  localDrafts.clear(); pageNotices.clear()
  try {
    const [list, students] = await Promise.all([importCards.list(sid), fetchStudents()])
    if (current !== generation || disposed) return
    pages.value = list.items; roster.value = students
    if (unfinished.value) await prepare(sid)
  } catch (e) { if (current === generation) error.value = e instanceof Error ? e.message : '读取答题卡失败，请刷新页面。' }
  finally { if (current === generation && !disposed) { busy.value = false; progress.value = null } }
}, { immediate: true })
onBeforeUnmount(() => { disposed = true; stopped.value = true })
</script>

<template>
  <div class="import-originals">
    <p v-if="error" class="import-cards-error" role="alert">{{ error }}</p>
    <p v-if="message" class="import-cards-message" role="status">{{ message }}</p>
    <details v-if="uploadErrors.length" class="import-cards-error" open>
      <summary>{{ uploadErrors.length }} 个文件上传失败，可重新添加这些文件</summary>
      <ul class="import-cards-error-details app-notice app-notice-detail" data-tone="error">
        <li v-for="item in uploadErrors" :key="item">{{ item }}</li>
      </ul>
    </details>
    <div v-if="progress" class="import-cards-progress" role="status">
      <span>{{ progress.label }} · {{ progress.done }} / {{ progress.total }}</span>
      <progress :value="progress.done" :max="progress.total" :aria-label="progress.label"></progress>
      <AppButton variant="ghost" :disabled="stopped" @click="stopped = true">暂停</AppButton>
    </div>

    <template v-if="!selected">
      <div class="import-cards-drop" :class="{ 'is-dragging': dragging }" :aria-busy="busy"
        @dragover.prevent="dragging = !busy" @dragleave.self="dragging = false" @drop.prevent="onDrop">
        <div>
          <strong>把答题卡拖到这里</strong>
          <p>支持文件夹、图片和 PDF。重复文件自动跳过。</p>
          <p>文件名中的姓名对应学生，(1) 对应正面，(2) 对应反面。</p>
        </div>
        <details ref="addMenu" class="import-cards-add fx-disclosure-popover">
          <summary :aria-disabled="busy" @click="busy && $event.preventDefault()">添加答题卡</summary>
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
          <p><strong>{{ mappedStudents }} 名学生 · {{ pages.length }} 张图片</strong><span v-if="pendingCount"> · {{ pendingCount }} 份待处理</span></p>
          <AppButton v-if="unfinished" variant="secondary" :disabled="busy" @click="run(prepare)">继续整理</AppButton>
        </div>
        <div class="import-cards-browser">
          <aside class="import-cards-students" aria-label="学生答题卡列表">
            <div class="import-cards-search">
              <label for="import-cards-student-search">查找学生</label>
              <StudentSearchInput v-model="search" input-id="import-cards-student-search" label="查找学生答题卡" :students="searchStudents" />
            </div>
            <TCheckbox v-if="pendingCount" class="import-cards-pending-filter" v-model="onlyPending">只看待处理（{{ pendingCount }}）</TCheckbox>
            <ul v-content-change="pageIndex" class="import-cards-student-list">
              <li v-for="group in visibleGroups" :key="group.key">
                <button type="button" :aria-pressed="activeKey === group.key" @click="chooseStudent(group)">
                  <strong>{{ group.name }}<small v-if="group.className">{{ group.className }}</small></strong>
                  <span :class="{ 'is-pending': attention(group) }">{{ attention(group) || ((group.pages.some(p => p.card_side) ? '正反面已对应' : group.pages.length + ' 页已对应') + ' · ' + questionCount(group) + ' 题') }}</span>
                </button>
              </li>
            </ul>
            <p v-if="!visibleGroups.length" class="import-cards-empty">没有符合条件的答题卡。</p>
            <nav v-if="pageCount > 1" class="import-cards-pagination" aria-label="学生答题卡分页">
              <AppButton variant="secondary" :disabled="pageIndex === 1" @click="pageIndex--">上一页</AppButton>
              <span>{{ pageIndex }} / {{ pageCount }}</span>
              <AppButton variant="secondary" :disabled="pageIndex === pageCount" @click="pageIndex++">下一页</AppButton>
            </nav>
          </aside>
          <div v-if="activeGroup && viewedPage" class="import-card-reader">
            <div class="import-card-reader-head">
              <div><h3>{{ activeGroup.name }}</h3><span v-if="attention(activeGroup)" class="import-cards-state is-pending">{{ attention(activeGroup) }}</span></div>
              <AppButton variant="ghost" :disabled="busy" @click="edit(viewedPage)">调整对应</AppButton>
            </div>
            <div class="import-card-sides" role="group" aria-label="答题卡页面">
              <button v-for="(page, index) in activeGroup.pages" :key="page.id" type="button"
                :aria-pressed="viewedPage.id === page.id" @click="choosePage(page)">{{ cardSideLabel(page) }}<span v-if="activeGroup.pages.filter(p => p.card_side === page.card_side).length > 1"> · {{ index + 1 }}</span></button>
              <span>{{ focusQuestion ? '第 ' + focusQuestion.replace(/^Q/, '') + ' 题' : '整页' }}</span>
            </div>
            <div class="import-card-questions" role="group" aria-label="按题号查看答题卡">
              <span>题号</span><button v-for="qid in questionIds" :key="qid" type="button" :aria-label="'第 ' + qid.replace(/^Q/, '') + ' 题'"
                :disabled="!hasQuestion(qid)" :aria-pressed="focusQuestion === qid" @click="chooseQuestion(qid)">{{ qid.replace(/^Q/, '') }}</button>
            </div>
            <p v-if="focusQuestion && sharedQuestions?.includes('、')" class="import-cards-hint">第 {{ sharedQuestions }} 题共用此答题框。</p>
            <div v-if="questionPieces.length > 1" class="import-card-pieces" role="group" aria-label="此题的多个题框">
              <button v-for="(piece, index) in questionPieces" :key="index" type="button" :aria-pressed="pieceIndex === index" @click="pieceIndex = index">{{ cardSideLabel(piece.page) }} · 题框 {{ index + 1 }}</button>
            </div>
            <p v-if="pageNotices.has(viewedPage.id)" class="import-cards-error">{{ pageNotices.get(viewedPage.id) }}</p>
            <div ref="viewport" class="import-card-viewport">
              <svg role="img" :aria-label="activeGroup.name + ' · ' + cardSideLabel(viewedPage) + (focusQuestion ? ' · 第 ' + focusQuestion.replace(/^Q/, '') + ' 题' : ' · 整页')"
                :viewBox="[viewBox.x, viewBox.y, viewBox.w, viewBox.h].join(' ')" :width="viewBox.w" :height="viewBox.h">
                <image :href="viewedPage.image_url" :width="viewedPage.width" :height="viewedPage.height" />
              </svg>
            </div>
            <p class="import-cards-filename">{{ viewedPage.filename }}</p>
          </div>
        </div>
      </template>
    </template>

    <div v-else class="import-card-editor">
      <div class="import-card-editor-head">
        <AppButton variant="ghost" :disabled="busy" @click="closeEditor">返回查看</AppButton>
        <div><strong>调整{{ cardSideLabel(selected) }}对应</strong><span>{{ selected.filename }}</span></div>
      </div>
      <fieldset class="import-card-owner" :disabled="busy">
        <legend>这张图片的学生</legend>
        <StudentMatchSelect :disabled="busy" :model-value="selected.student_id ?? undefined" :students="roster" aria-label="这张图片的学生"
          @update:model-value="selected.student_id = $event ?? null" />
        <AppButton :disabled="busy" @click="propose">重新识别题框</AppButton>
      </fieldset>
      <div class="import-card-save">
        <TCheckbox v-if="peers.length" v-model="applyLayout" :disabled="busy">题框调整应用到同一面的 {{ peers.length + 1 }} 张图片，各图片保留原来的学生对应</TCheckbox>
        <p v-else>调整题号或题框后保存。</p>
        <AppButton variant="primary" :disabled="busy" @click="save">保存调整</AppButton>
      </div>
      <TemplateRegionEditor :key="editorKey" v-model="editor" :images="images" :manual-question-options="options"
        :automatic-candidates="questionIds" :issues="[]" :read-only="busy" :single-page="true" @finish="save" @exit="closeEditor" />
    </div>
  </div>
</template>
