<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { importCards, type ImportCardPage, type ImportDiagnosisPreview } from '../../api/score-import'
import { fetchStudents, type StudentSummary } from '../../api/students'
import AppButton from '../design-system/AppButton.vue'
import StudentMatchSelect from '../scan-grading/StudentMatchSelect.vue'
import TemplateRegionEditor, { type EditorState } from '../template-regions/TemplateRegionEditor.vue'
import { cardLayouts, cardQuestionLabel, droppedCardFiles, isCardFile, scaleCardRegions, type CardUpload } from '../../utils/import-cards'
import { useJobStore } from '../../stores/jobs'
import { jobApi } from '../../api/jobs'
import { useConfirm } from '../../composables/useConfirm'
import '../../styles/template-regions.css'
import '../../styles/import-cards.css'

const props = defineProps<{ sessionId: number; questionIds: string[] }>()
const pages = ref<ImportCardPage[]>([])
const roster = ref<StudentSummary[]>([])
const selected = ref<ImportCardPage | null>(null)
const editor = ref<EditorState>({ revision: 1, regions: [] })
const editorKey = ref(0)
const busy = ref(false)
const message = ref('')
const error = ref('')
const pageNotices = reactive(new Map<number, string>())
const uploadErrors = ref<string[]>([])
const layoutPageId = ref<number | null>(null)
const applyLayout = ref(true)
const localDrafts = reactive(new Map<number, { page: ImportCardPage; editor: EditorState }>())
const plan = ref<ImportDiagnosisPreview | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)
const addMenu = ref<HTMLDetailsElement | null>(null)
const search = ref('')
const filter = ref('pending')
const pageIndex = ref(1)
const progress = ref<{ label: string; done: number; total: number } | null>(null)
const canStop = ref(false)
const dragging = ref(false)
const stopped = ref(false)
let disposed = false
let generation = 0
const jobs = useJobStore()
const { confirm } = useConfirm()
const options = computed(() => props.questionIds.map(value => ({ value, label: '第 ' + value.replace(/^Q/, '') + ' 题' })))
const images = computed(() => ({
  front: { url: selected.value?.image_url ?? '', width: selected.value?.width ?? 1, height: selected.value?.height ?? 1 },
  back: { url: '', width: 1, height: 1 },
}))
const layouts = computed(() => cardLayouts(pages.value))
const mappedCount = computed(() => pages.value.filter(p => p.student_id && p.regions.length).length)
const pendingCount = computed(() => pages.value.filter(needsAttention).length)
const selectedGroup = computed(() => layouts.value.find(group => group.pages.some(p => p.id === selected.value?.id)))
const peers = computed(() => (selectedGroup.value?.pages ?? []).filter(p => p.id !== selected.value?.id && !localDrafts.has(p.id)))
const filteredPages = computed(() => pages.value.filter(page => {
  const term = search.value.trim().toLocaleLowerCase()
  return (filter.value !== 'pending' || needsAttention(page))
    && (!term || [page.filename, page.student_name, page.class_name].join(' ').toLocaleLowerCase().includes(term))
}))
const pageCount = computed(() => Math.max(1, Math.ceil(filteredPages.value.length / 12)))
const visiblePages = computed(() => filteredPages.value.slice((pageIndex.value - 1) * 12, pageIndex.value * 12))
const mappedStudents = computed(() => new Set(pages.value.flatMap(p => p.student_id ? [p.student_id] : [])).size)
function needsAttention(page: ImportCardPage) {
  return !page.student_id || !page.regions.length || localDrafts.has(page.id) || pageNotices.has(page.id)
}
function statusLabel(page: ImportCardPage) {
  if (localDrafts.has(page.id)) return '有未保存修改'
  if (!page.student_id && !page.regions.length) return '学生与题区待确认'
  if (!page.student_id) return '学生待确认'
  if (!page.regions.length) return '题区待确认'
  return pageNotices.has(page.id) ? '待核对' : '已对应'
}
function editorRegions() {
  return editor.value.regions.map(r => ({ question_id: r.mapped_question_id!, x: r.x, y: r.y, w: r.w, h: r.h }))
}
async function run(action: (sid: number) => Promise<void>) {
  if (busy.value) return
  busy.value = true; stopped.value = false; error.value = ''
  const sid = props.sessionId
  try { await action(sid) } catch (e) { error.value = e instanceof Error ? e.message : '操作失败，请重试' }
  finally { busy.value = false; progress.value = null; canStop.value = false }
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
function select(page: ImportCardPage, restore = true) {
  if (restore) rememberDraft()
  editorKey.value++
  layoutPageId.value = null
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
function copyLayout() {
  const page = selected.value
  const source = pages.value.find(p => p.id === layoutPageId.value)
  if (!page || !source) return
  select({ ...page, regions: scaleCardRegions(source.regions, source, page) }, false)
  message.value = '已载入题区。检查后保存；本页学生对应保持原样。'
}
async function prepare(sid: number) {
  canStop.value = true
  const pending = pages.value.filter(p => (!p.student_id || !p.regions.length) && !localDrafts.has(p.id))
  let done = 0
  let reused = 0
  for (const old of pending) {
    if (stopped.value || disposed) break
    progress.value = { label: '识别学生与题区', done, total: pending.length }
    try {
      const proposal = await importCards.propose(sid, old.id)
      if (disposed) break
      const page = { ...old, student_id: old.student_id ?? proposal.student_id,
        regions: old.regions.length ? old.regions : proposal.regions }
      if (page.student_id !== old.student_id || JSON.stringify(page.regions) !== JSON.stringify(old.regions)) {
        pages.value = (await importCards.save(sid, page)).items
      }
      if (proposal.layout_source_id) reused++
      if (!page.student_id || !page.regions.length) pageNotices.set(page.id, proposal.message || '请核对本页学生和题区。')
      else pageNotices.delete(page.id)
    } catch (e) {
      pageNotices.set(old.id, e instanceof Error ? e.message : '本页识别失败，可重新识别或手动核对。')
    }
    done++
  }
  plan.value = null
  filter.value = 'pending'
  message.value = (stopped.value ? '已暂停，已保存的对应保留。' : '自动整理完成。')
    + '本次处理 ' + done + ' 页，其中 ' + reused + ' 页复用了已有题区。'
}
async function upload(sid: number, incoming: CardUpload[]) {
  const accepted = incoming.filter(item => isCardFile(item.path))
  if (!accepted.length) throw new Error('没有可导入的图片或 PDF，请重新选择。')
  uploadErrors.value = []
  canStop.value = true
  let done = 0
  for (const item of accepted) {
    if (stopped.value || disposed) break
    progress.value = { label: '上传答题卡', done, total: accepted.length }
    try { pages.value = (await importCards.upload(sid, item.file, item.path)).items }
    catch (e) { uploadErrors.value.push(item.path + '：' + (e instanceof Error ? e.message : '上传失败，请重新添加此文件')) }
    done++
  }
  plan.value = null
  if (!stopped.value && !disposed) await prepare(sid)
  else message.value = '上传已暂停，已保存的文件保留。点击识别未完成页可继续。'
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
async function propose() {
  const page = selected.value
  if (!page) return
  await run(async sid => {
    const result = await importCards.propose(sid, page.id, false)
    select({ ...page, regions: result.regions, student_id: page.student_id ?? result.student_id }, false)
    message.value = result.message || '本页题区已重新识别，检查后保存。'
  })
}
async function save() {
  const page = selected.value
  if (!page) return
  await run(async sid => {
    if (editor.value.regions.some(r => !r.mapped_question_id)) throw new Error('请给每个题区选择题号。')
    const regions = editorRegions()
    if (!regions.length) throw new Error('请先识别、载入或框选本页题区。')
    const targets = [{ ...page, regions }]
    if (applyLayout.value) targets.push(...peers.value.map(target => ({ ...target, regions: scaleCardRegions(regions, page, target) })))
    pages.value = (await importCards.saveMany(sid, targets)).items
    for (const target of targets) { localDrafts.delete(target.id); pageNotices.delete(target.id) }
    selected.value = null; plan.value = null
    message.value = '已保存 ' + targets.length + ' 页题区。' + (page.student_id ? '各页学生对应已保留。' : '本页学生仍待确认，可稍后补选。')
  })
}
async function preview() {
  await run(async sid => { plan.value = await importCards.preview(sid) })
}
async function start() {
  if (!plan.value) return
  const current = plan.value
  const accepted = await confirm({ title: '开始原卷诊断', message: '本次最多发送 ' + current.request_count + ' 次模型请求，会产生模型费用。教师原分保持不变。', confirmLabel: '确认并开始' })
  if (!accepted) return
  await run(async sid => {
    const result = await importCards.start(sid, current)
    jobs.track(await jobApi.getJob(result.job_id))
    message.value = '诊断已开始，可在任务中心查看进度，完成后进入人工干预核对。'
    plan.value = null
  })
}
watch([filter, search], () => { pageIndex.value = 1 })
watch(pageCount, count => { pageIndex.value = Math.min(pageIndex.value, count) })
watch(() => props.sessionId, async sid => {
  const current = ++generation
  stopped.value = true
  busy.value = true
  pages.value = []; roster.value = []; selected.value = null; plan.value = null
  localDrafts.clear(); pageNotices.clear()
  try {
    const [list, students] = await Promise.all([importCards.list(sid), fetchStudents()])
    if (current !== generation || disposed) return
    pages.value = list.items; roster.value = students
  } catch (e) { if (current === generation) error.value = e instanceof Error ? e.message : '读取答题卡失败，请刷新页面。' }
  finally { if (current === generation && !disposed) busy.value = false }
}, { immediate: true })
onBeforeUnmount(() => { disposed = true; stopped.value = true })
</script>

<template>
  <section class="import-originals" aria-labelledby="import-originals-title">
    <h2 id="import-originals-title">答题卡与作答诊断</h2>
    <p class="import-cards-intro">上传已校准的扫描件，自动匹配学生和题区。同版式直接复用，只需核对未确定的页面。</p>
    <p v-if="error" class="import-cards-error" role="alert">{{ error }}</p>
    <p v-if="message" class="import-cards-message" role="status">{{ message }}</p>
    <details v-if="uploadErrors.length" class="import-cards-error" open>
      <summary>{{ uploadErrors.length }} 个文件上传失败，可重新添加这些文件</summary>
      <ul><li v-for="item in uploadErrors" :key="item">{{ item }}</li></ul>
    </details>
    <div v-if="progress" class="import-cards-progress" role="status">
      <span>{{ progress.label }} · {{ progress.done }} / {{ progress.total }}</span>
      <progress :value="progress.done" :max="progress.total" :aria-label="progress.label"></progress>
      <AppButton v-if="canStop" variant="ghost" :disabled="stopped" @click="stopped = true">处理完当前页后暂停</AppButton>
    </div>

    <template v-if="!selected">
      <div class="import-cards-drop" :class="{ 'is-dragging': dragging }" :aria-busy="busy"
        @dragover.prevent="dragging = !busy" @dragleave.self="dragging = false" @drop.prevent="onDrop">
        <div><strong>拖入图片、PDF 或文件夹</strong><p>可一起拖入多个文件夹，也可继续添加。重复文件会自动跳过。</p></div>
        <details ref="addMenu" class="import-cards-add">
          <summary :aria-disabled="busy" @click="busy && $event.preventDefault()">添加答题卡</summary>
          <div class="import-cards-add-options">
            <AppButton variant="ghost" :disabled="busy" @click="pick('files')">选择图片或 PDF</AppButton>
            <AppButton variant="ghost" :disabled="busy" @click="pick('folder')">选择文件夹</AppButton>
          </div>
        </details>
        <input ref="fileInput" type="file" aria-label="添加答题卡文件" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp" multiple hidden @change="onPicked">
        <input ref="folderInput" type="file" aria-label="添加答题卡文件夹" webkitdirectory multiple hidden @change="onPicked">
      </div>
      <template v-if="pages.length">
        <div class="import-cards-summary">
          <p><strong>{{ pages.length }} 页原卷</strong> · 已对应 {{ mappedStudents }} 名学生、{{ mappedCount }} 页<span v-if="pendingCount"> · {{ pendingCount }} 页待核对</span></p>
          <AppButton v-if="pendingCount" :disabled="busy" @click="run(prepare)">识别未完成页</AppButton>
        </div>
        <details v-if="layouts.length" class="import-cards-layouts">
          <summary>{{ layouts.length }} 种题区版式 · 可检查代表页，一次调整同版式题区</summary>
          <ul><li v-for="(layout, index) in layouts" :key="layout.source.id">
            <span>版式 {{ index + 1 }} · {{ cardQuestionLabel(layout.source) }} · {{ layout.pages.length }} 页</span>
            <AppButton variant="ghost" :disabled="busy" @click="select(layout.source)">核对版式 {{ index + 1 }}</AppButton>
          </li></ul>
        </details>
        <div class="import-cards-filters">
          <label>显示 <select v-model="filter" class="app-input" aria-label="显示答题卡页面" :disabled="busy"><option value="pending">待核对（{{ pendingCount }}）</option><option value="all">全部页面（{{ pages.length }}）</option></select></label>
          <label class="import-cards-search">查找页面 <input v-model="search" class="app-input" type="search" placeholder="姓名、班级或文件名" aria-label="查找答题卡页面"></label>
        </div>
        <ul v-if="visiblePages.length" class="import-cards-pages">
          <li v-for="page in visiblePages" :key="page.id">
            <img :src="page.image_url" alt="" loading="lazy" width="48" height="64">
            <div class="import-cards-page-info">
              <strong>{{ page.student_name || '学生待确认' }}<span v-if="page.class_name"> · {{ page.class_name }}</span></strong>
              <span>{{ page.filename }} · 文件内第 {{ page.page_number }} 页</span>
              <span>{{ cardQuestionLabel(page) }}</span>
              <p v-if="pageNotices.has(page.id)" class="import-cards-error">{{ pageNotices.get(page.id) }}</p>
            </div>
            <span class="import-cards-state" :class="{ 'is-pending': needsAttention(page) }">{{ statusLabel(page) }}</span>
            <AppButton :disabled="busy" :aria-label="`核对 ${page.filename} 第 ${page.page_number} 页`" @click="select(page)">{{ needsAttention(page) ? '核对' : '查看' }}</AppButton>
          </li>
        </ul>
        <p v-else class="import-cards-empty">{{ search ? '没有符合条件的页面。' : '没有待核对页面。可以查看诊断范围，或切换到全部页面检查原卷。' }}</p>
        <nav v-if="pageCount > 1" class="import-cards-pagination" aria-label="答题卡分页">
          <AppButton variant="ghost" :disabled="pageIndex === 1" @click="pageIndex--">上一页</AppButton>
          <span>{{ pageIndex }} / {{ pageCount }}</span>
          <AppButton variant="ghost" :disabled="pageIndex === pageCount" @click="pageIndex++">下一页</AppButton>
        </nav>
        <div class="import-cards-diagnosis">
          <p>页面对应保存后，再确认模型诊断范围。原成绩与排名保持不变。</p>
          <div><AppButton variant="primary" :disabled="busy || !mappedCount" @click="preview">查看诊断范围</AppButton><a href="/grading">进入人工干预</a></div>
        </div>
        <div v-if="plan" class="import-cards-plan">
          <p>待诊断 {{ plan.request_count }} 项学生作答，最多 {{ plan.request_count }} 次初始模型请求。</p>
          <p v-if="pendingCount">还有 {{ pendingCount }} 页待核对，本次只包含已对应的题目。</p>
          <details v-if="plan.blocked.length"><summary>{{ plan.blocked.length }} 项尚缺题区、成绩或判定依据</summary>
            <ul><li v-for="item in plan.blocked" :key="`${item.student_id}-${item.question_id}`">{{ roster.find(s => s.id === item.student_id)?.name }} · {{ item.question_id }}：{{ item.reason }}</li></ul>
          </details>
          <AppButton variant="primary" :disabled="busy || !plan.request_count" @click="start">开始作答诊断</AppButton>
        </div>
      </template>
    </template>

    <div v-else class="import-card-editor">
      <div class="import-card-editor-head">
        <AppButton variant="ghost" :disabled="busy" @click="closeEditor">返回页面列表</AppButton>
        <div><strong>{{ selected.filename }}</strong><span>文件内第 {{ selected.page_number }} 页 · {{ selected.width }} × {{ selected.height }} 像素</span></div>
      </div>
      <fieldset class="import-card-owner" :disabled="busy">
        <legend>本页学生</legend>
        <StudentMatchSelect :model-value="selected.student_id ?? undefined" :students="roster" aria-label="本页学生" placeholder="搜索姓名、学号或班级"
          @update:model-value="selected.student_id = $event ?? null" />
        <AppButton :disabled="busy" @click="propose">重新识别本页</AppButton>
      </fieldset>
      <div class="import-card-layout-actions">
        <label>采用已有版式 <select v-model="layoutPageId" class="app-input" :disabled="busy">
          <option :value="null">请选择版式</option><option v-for="(layout, index) in layouts" :key="layout.source.id" :value="layout.source.id">版式 {{ index + 1 }} · {{ cardQuestionLabel(layout.source) }}</option>
        </select></label>
        <AppButton :disabled="busy || !layoutPageId" @click="copyLayout">载入题区</AppButton>
      </div>
      <div class="import-card-save">
        <label v-if="peers.length"><input v-model="applyLayout" type="checkbox" :disabled="busy">题区调整同时应用到相同题区的 {{ peers.length + 1 }} 页，保留各页学生对应</label>
        <p v-else>检查题号与作答范围后保存。学生不明确时，可以先保存题区。</p>
        <AppButton variant="primary" :disabled="busy" @click="save">{{ applyLayout && peers.length ? `保存并应用到 ${peers.length + 1} 页` : '保存本页对应' }}</AppButton>
      </div>
      <TemplateRegionEditor :key="editorKey" v-model="editor" :images="images" :manual-question-options="options"
        :automatic-candidates="questionIds" :issues="[]" :read-only="busy" :single-page="true" @finish="save" @exit="closeEditor" />
    </div>
  </section>
</template>
