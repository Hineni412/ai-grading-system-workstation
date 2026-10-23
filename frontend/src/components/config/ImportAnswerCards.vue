<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { importCards, type ImportCardPage, type ImportDiagnosisPreview } from '../../api/score-import'
import { fetchStudents, type StudentSummary } from '../../api/students'
import AppButton from '../design-system/AppButton.vue'
import TemplateRegionEditor, { type EditorState } from '../template-regions/TemplateRegionEditor.vue'
import { useJobStore } from '../../stores/jobs'
import { jobApi } from '../../api/jobs'
import { useConfirm } from '../../composables/useConfirm'
import '../../styles/template-regions.css'

const props = defineProps<{ sessionId: number; questionIds: string[] }>()
const pages = ref<ImportCardPage[]>([])
const roster = ref<StudentSummary[]>([])
const selected = ref<ImportCardPage | null>(null)
const editor = ref<EditorState>({ revision: 1, regions: [] })
const editorKey = ref(0)
const busy = ref(false)
const message = ref('')
const error = ref('')
const layoutPageId = ref<number | null>(null)
const localDrafts = new Map<number, { page: ImportCardPage; editor: EditorState }>()
const plan = ref<ImportDiagnosisPreview | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)
const jobs = useJobStore()
const { confirm } = useConfirm()
const options = computed(() => props.questionIds.map(value => ({ value, label: `第 ${value.replace(/^Q/, '')} 题` })))
const images = computed(() => ({
  front: { url: selected.value?.image_url ?? '', width: selected.value?.width ?? 1, height: selected.value?.height ?? 1 },
  back: { url: '', width: 1, height: 1 },
}))
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await action() } catch (e) { error.value = e instanceof Error ? e.message : '操作失败，请重试' }
  finally { busy.value = false }
}
function select(page: ImportCardPage, restore = true) {
  if (restore && selected.value) localDrafts.set(selected.value.id, {
    page: JSON.parse(JSON.stringify(selected.value)), editor: JSON.parse(JSON.stringify(editor.value)),
  })
  editorKey.value++
  const existing = restore ? localDrafts.get(page.id) : null
  if (existing) { selected.value = existing.page; editor.value = existing.editor; return }
  selected.value = JSON.parse(JSON.stringify(page)) as ImportCardPage
  editor.value = { revision: page.revision, regions: page.regions.map((r, i) => ({
    ...r, region_uuid: `import-${page.id}-${i}`, page: 'front', region_order: i + 1,
    mapped_question_id: r.question_id, mapping_status: 'manual', is_confirmed: true,
  })) }
}
function copyLayout() {
  const page = selected.value
  const source = pages.value.find(p => p.id === layoutPageId.value)
  if (!page || !source) return
  const regions = source.regions.map(r => ({ question_id: r.question_id,
    x: Math.round(r.x / source.width * page.width), y: Math.round(r.y / source.height * page.height),
    w: Math.max(1, Math.floor(r.w / source.width * page.width)), h: Math.max(1, Math.floor(r.h / source.height * page.height)),
  }))
  select({ ...page, regions }, false)
  message.value = '题区已按页面尺寸换算。请检查本页排版和学生，再保存。'
}
async function upload(files: FileList | null) {
  if (!files) return
  await run(async () => {
    for (const file of Array.from(files)) {
      if (!/\.(pdf|png|jpe?g|tiff?|bmp|webp)$/i.test(file.name)) continue
      pages.value = (await importCards.upload(props.sessionId, file)).items
    }
    message.value = `已保存 ${pages.value.length} 页原卷，请核对学生和题区。`
    plan.value = null
  })
}
async function propose() {
  const page = selected.value
  if (!page) return
  await run(async () => {
    const result = await importCards.propose(props.sessionId, page.id)
    select({ ...page, regions: result.regions, student_id: result.student_id ?? page.student_id }, false)
    message.value = '本地识别建议已显示。请检查学生、题号和框选范围后保存。'
  })
}
async function save() {
  const page = selected.value
  if (!page) return
  await run(async () => {
    if (!page.student_id) throw new Error('请先选择本页学生')
    if (editor.value.regions.some(r => !r.mapped_question_id)) throw new Error('请给每个题区选择题号')
    page.regions = editor.value.regions.map(r => ({ question_id: r.mapped_question_id!, x: r.x, y: r.y, w: r.w, h: r.h }))
    pages.value = (await importCards.save(props.sessionId, page)).items
    const saved = pages.value.find(p => p.id === page.id)
    localDrafts.delete(page.id)
    if (saved) select(saved, false)
    message.value = '学生和题区已保存。'; plan.value = null
  })
}
async function start() {
  if (!plan.value) return
  const current = plan.value
  const accepted = await confirm({ title: '开始原卷诊断', message: `本次最多发送 ${current.request_count} 次模型请求，会产生模型费用。教师原分保持不变。`, confirmLabel: '确认并开始' })
  if (!accepted) return
  await run(async () => {
    const result = await importCards.start(props.sessionId, current)
    jobs.track(await jobApi.getJob(result.job_id))
    message.value = '诊断已开始，可在任务中心查看进度，完成后进入人工干预核对。'
    plan.value = null
  })
}
watch(() => props.sessionId, () => run(async () => {
  pages.value = (await importCards.list(props.sessionId)).items
  roster.value = await fetchStudents()
  selected.value = null; plan.value = null
  localDrafts.clear()
}), { immediate: true })
</script>

<template>
  <section class="import-originals" aria-labelledby="import-originals-title">
    <h2 id="import-originals-title">答题卡与作答诊断</h2>
    <p>可先导入成绩，稍后补传图片或扫描 PDF。每页分别确认学生和题区，跨页作答使用同一题号。</p>
    <div class="import-actions">
      <input ref="fileInput" type="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp" multiple hidden @change="upload(($event.target as HTMLInputElement).files)">
      <input ref="folderInput" type="file" webkitdirectory multiple hidden @change="upload(($event.target as HTMLInputElement).files)">
      <AppButton variant="secondary" :disabled="busy" @click="fileInput?.click()">上传答题卡</AppButton>
      <AppButton variant="secondary" :disabled="busy" @click="folderInput?.click()">选择图片文件夹</AppButton>
      <AppButton variant="secondary" :disabled="busy || !pages.length" @click="run(async () => { plan = await importCards.preview(sessionId) })">查看诊断范围</AppButton>
      <a href="/grading">进入人工干预</a>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <div v-if="plan">
      <p>待诊断 {{ plan.request_count }} 题，最多 {{ plan.request_count }} 次初始请求。已保存结果不会重复发送。</p>
      <details v-if="plan.blocked.length"><summary>{{ plan.blocked.length }} 项尚缺题区或判定依据</summary>
        <ul><li v-for="item in plan.blocked" :key="`${item.student_id}-${item.question_id}`">{{ roster.find(s => s.id === item.student_id)?.name }} · {{ item.question_id }}：{{ item.reason }}</li></ul>
      </details>
      <AppButton :disabled="busy || plan.request_count === 0" @click="start">开始作答诊断</AppButton>
    </div>
    <label v-if="pages.length">选择原卷页面
      <select class="app-input" :disabled="busy" :value="selected?.id ?? ''" @change="select(pages.find(p => p.id === Number(($event.target as HTMLSelectElement).value))!)">
        <option disabled value="">请选择</option>
        <option v-for="page in pages" :key="page.id" :value="page.id">{{ page.filename }} · 第 {{ page.page_number }} 页 · {{ page.student_name || '学生未确认' }} · {{ page.regions.length }} 个题区</option>
      </select>
    </label>
    <div v-if="selected" class="import-page-editor">
      <div class="import-actions">
        <label>本页学生 <select v-model="selected.student_id" class="app-input" :disabled="busy">
          <option :value="null">请选择学生</option><option v-for="student in roster" :key="student.id" :value="student.id">{{ student.class_name }}班 · {{ student.name }}</option>
        </select></label>
        <AppButton variant="secondary" :disabled="busy" @click="propose">本地识别学生和题区</AppButton>
        <AppButton :disabled="busy" @click="save">保存本页对应</AppButton>
      </div>
      <details><summary>复用已确认页面的题区</summary>
        <p>适用于同一版式。换卷或排版变化时先检查题号与框选范围。</p>
        <label>来源页面 <select v-model="layoutPageId" class="app-input"><option :value="null">请选择</option><option v-for="page in pages.filter(p => p.id !== selected?.id && p.regions.length)" :key="page.id" :value="page.id">{{ page.filename }} · 第 {{ page.page_number }} 页</option></select></label>
        <AppButton variant="secondary" :disabled="busy || !layoutPageId" @click="copyLayout">载入题区建议</AppButton>
      </details>
      <TemplateRegionEditor :key="editorKey" v-model="editor"
        :images="images" :manual-question-options="options" :automatic-candidates="questionIds" :issues="[]"
        :read-only="busy" :single-page="true" @finish="save" />
    </div>
  </section>
</template>

<style scoped>
.import-originals { margin-block: var(--space-5); padding-block: var(--space-4); border-top: 1px solid var(--color-border-default); }
.import-originals h2 { margin-block-end: var(--space-2); }
.import-actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); margin-block: var(--space-3); }
.import-originals p { max-width: 72ch; }
.import-page-editor { min-width: 0; margin-block-start: var(--space-3); }
</style>
