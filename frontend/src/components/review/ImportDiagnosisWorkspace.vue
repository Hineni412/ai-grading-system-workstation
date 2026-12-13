<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { importCards, type ImportDiagnosis, type ImportDiagnosisList, type ImportDiagnosisValue, type ImportCheck } from '../../api/score-import'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { formatClassName } from '../../utils/class-label'
import { useConfirm } from '../../composables/useConfirm'
import { useJobStore } from '../../stores/jobs'
import { jobApi } from '../../api/jobs'
import { isAmbiguousWriteError } from '../../api/errors'
const props = defineProps<{ sessionId: number }>()
const data = ref<ImportDiagnosisList>({ items: [], total: 0, checks: [] })
const selected = ref<ImportDiagnosis | null>(null)
const draft = ref<ImportDiagnosisValue | null>(null)
const beforeUnknown = ref<ImportDiagnosisValue | null>(null)
const baseline = ref('')
const dirty = computed(() => !!draft.value && baseline.value !== JSON.stringify(draft.value))
// 只在当前考试页面内保留改动，不跨版本恢复。
const edits = ref(new Map<string, { revision: number; state: string; draft: ImportDiagnosisValue }>())
const rowKey = (row: ImportDiagnosis) => `${row.student_id}:${row.question_id}`
const nav = ref<HTMLElement>()
const editor = ref<HTMLElement>()
const imageScroll = ref<HTMLElement>()
const imageFailed = ref(false)
const retryImageKey = ref(0)
const savedAwaitingReload = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const offset = ref(0)
const onlyPending = ref(true)
const imagePage = ref(0)
const zoom = ref(100)
const { confirm } = useConfirm()
const jobs = useJobStore()
const activeBox = ref<number[] | null>(null)
const states: Record<string, string> = { pending: '尚未诊断', running: '诊断中', usable: '可用', review: '待复核', confirmed: '已复核', stale: '原卷或依据已变', unknown_result: '请求结果待核对', response_saved: '返回已保存，待接收', failed: '诊断失败' }
const pendingStates = ['review', 'stale', 'unknown_result', 'response_saved', 'failed']
const pointStates = { met: '达成', not_met: '未达成', uncertain: '不确定', unreadable: '无法辨认' }
const checks = computed(() => data.value.checks.filter(c => c.state === 'review'))
const rows = computed(() => data.value.items.filter(r => !onlyPending.value || pendingStates.includes(r.state) || checks.value.some(c => c.student_id === r.student_id && c.question_ids.includes(r.question_id))))
const canConfirm = computed(() => !savedAwaitingReload.value && selected.value && !['running', 'pending', 'stale'].includes(selected.value.state))
const canRecover = computed(() => selected.value?.job_id && ['unknown_result', 'response_saved', 'failed'].includes(selected.value.state))
const criteriaPoints = computed(() => (selected.value?.criteria?.evidence?.parts ?? []).flatMap(part => part.evidence_points))
const pointNames = computed(() => Object.fromEntries((selected.value?.criteria?.evidence?.parts ?? []).flatMap(part => part.evidence_points.map(p => [p.evidence_point_id, p.target]))))
const selectedChecks = computed(() => checks.value.filter(c => c.student_id === selected.value?.student_id && c.question_ids.includes(selected.value?.question_id ?? '')))
function leaveWithDrafts() {
  if (!dirty.value && !edits.value.size) return true
  return confirm({
    title: '离开作答诊断？',
    message: '还有诊断修改未保存，离开后会丢失这些修改。教师原分保持不变。',
    confirmLabel: '离开',
    cancelLabel: '留在本页',
    danger: true,
  })
}
onBeforeRouteLeave(leaveWithDrafts)
onBeforeRouteUpdate(to => !to.query.session || Number(to.query.session) === props.sessionId || leaveWithDrafts())
function warnBeforeClose(event: BeforeUnloadEvent) {
  if (!dirty.value && !edits.value.size) return
  event.preventDefault()
  event.returnValue = true
}
window.addEventListener('beforeunload', warnBeforeClose)
onBeforeUnmount(() => window.removeEventListener('beforeunload', warnBeforeClose))
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) { error.value = e instanceof Error ? e.message : '操作失败，请刷新后重试' }
  finally { busy.value = false }
}
function rememberDraft() {
  if (!selected.value || !draft.value || savedAwaitingReload.value) return
  const key = rowKey(selected.value)
  if (dirty.value) edits.value.set(key, {
    revision: selected.value.revision,
    state: selected.value.state,
    draft: draft.value,
  })
  else edits.value.delete(key)
}
function select(row?: ImportDiagnosis) {
  if (row === selected.value) return
  rememberDraft()
  beforeUnknown.value = null
  if (!row) {
    selected.value = null
    draft.value = null
    return
  }
  selected.value = row
  const value = JSON.parse(JSON.stringify(row.state === 'confirmed' ? row.teacher : row.candidate)) as ImportDiagnosisValue | null
  draft.value = { recognized_answer: '', is_correct: null, ...value, points: value?.points ?? [] }
  if (!['choice', 'single_choice', 'multi_choice', 'multiple_choice', 'fill_blank', 'direct_answer', 'judgement', 'true_false'].includes(row.question_type) && !draft.value?.points?.length) {
    draft.value.points = criteriaPoints.value.map(p => ({ evidence_point_id: p.evidence_point_id, state: 'uncertain', error_kind: 'none', depends_on: [], evidence: '' }))
  }
  baseline.value = JSON.stringify(draft.value)
  const edit = edits.value.get(rowKey(row))
  if (edit) {
    if (edit.revision === row.revision && edit.state === row.state) draft.value = edit.draft
    else error.value = '这份诊断已经更新，未套用旧版本的修改。请核对最新内容。'
  }
  edits.value.delete(rowKey(row))
  imagePage.value = 0
  zoom.value = 100
  activeBox.value = null
  imageFailed.value = false
  void nextTick(() => {
    editor.value?.scrollTo(0, 0)
    imageScroll.value?.scrollTo(0, 0)
    nav.value?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' })
  })
}
function selectVisible() {
  const previous = rows.value.find(r => r.student_id === selected.value?.student_id && r.question_id === selected.value.question_id)
  select(previous ?? rows.value[0])
}
watch(onlyPending, selectVisible)
async function load(start = offset.value) {
  const next = await importCards.diagnoses(props.sessionId, start)
  data.value = next
  offset.value = start
  selectVisible()
  savedAwaitingReload.value = false
}
async function refreshSaved(message: string) {
  notice.value = message
  savedAwaitingReload.value = true
  try { await load() } catch {
    error.value = '诊断列表刷新失败，请点击「刷新结果」核对。'
  }
}
async function save() {
  const row = selected.value
  if (!row || !draft.value || !canConfirm.value) return
  await run(async () => {
    await importCards.confirm(props.sessionId, [{ student_id: row.student_id, question_id: row.question_id, revision: row.revision, diagnosis: draft.value }])
    baseline.value = JSON.stringify(draft.value)
    beforeUnknown.value = null
    await refreshSaved('诊断已保存，教师原分保持不变。')
  })
}
async function acknowledge(check: ImportCheck) {
  await run(async () => {
    await importCards.confirm(props.sessionId, [], [{ student_id: check.student_id, scope_id: check.scope_id, revision: check.revision }])
    rememberDraft()
    await refreshSaved('已确认本次差异并保留原成绩。原卷或判定依据变化后会重新核对。')
  })
}
function unknown() {
  if (!draft.value) return
  beforeUnknown.value = JSON.parse(JSON.stringify(draft.value)) as ImportDiagnosisValue
  draft.value.is_correct = null
  draft.value.points.forEach(p => { p.state = 'uncertain'; p.error_kind = 'none'; p.depends_on = [] })
}
function undoUnknown() {
  if (!draft.value || !beforeUnknown.value) return
  draft.value.is_correct = beforeUnknown.value.is_correct
  const previous = beforeUnknown.value.points
  draft.value.points.forEach((p, index) => {
    const saved = previous[index]
    if (!saved) return
    p.state = saved.state
    p.error_kind = saved.error_kind
    p.depends_on = saved.depends_on
  })
  beforeUnknown.value = null
}
function showPage(page: number, box: number[] | null = null) {
  imagePage.value = page
  activeBox.value = box
  imageFailed.value = false
  void nextTick(() => {
    const scroll = imageScroll.value
    const target = scroll?.querySelector('rect')
    if (target) target.scrollIntoView({ block: 'center', inline: 'center' })
    else scroll?.scrollTo(0, 0)
  })
}
async function recover() {
  const row = selected.value
  if (!row) return
  await run(async () => {
    let received = false
    try {
      await importCards.recover(props.sessionId, row)
      received = true
      notice.value = '已在本机接收原返回，模型请求 0 次。'
    } catch (error) {
      if (!isAmbiguousWriteError(error)) throw error
      notice.value = '原返回的接收结果待核对。'
    }
    try {
      await load()
      if (!received) notice.value = '已重新读取诊断，请核对页面上保存的状态。'
    } catch {
      error.value = '诊断列表刷新失败，请点击「刷新结果」核对。'
    }
  })
}
async function retry() {
  const row = selected.value
  if (!row || busy.value) return
  await run(async () => {
    const targets = [{ student_id: row.student_id, question_id: row.question_id, revision: row.revision }]
    const plan = await importCards.preview(props.sessionId, targets)
    if (!plan.request_count) { notice.value = '当前题目尚不具备重新诊断条件，请检查原卷和入库依据。'; return }
    const prior = row.state === 'response_saved' ? '本机已有原返回，可先免费接收。' : row.state === 'unknown_result' ? '上次请求结果待核对，上次也可能已计费。' : ''
    if (!await confirm({ title: '重新诊断本题', message: `${prior}本次额外发送 ${plan.request_count} 次模型请求，会产生费用。`, confirmLabel: '确认重新发送' })) return
    const result = await importCards.start(props.sessionId, plan, targets)
    jobs.track(await jobApi.getJob(result.job_id))
    notice.value = '已提交，请在任务完成后刷新结果。'
  })
}
watch(() => props.sessionId, () => { offset.value = 0; void run(load) }, { immediate: true })
</script>
<template>
  <section class="import-diagnosis" aria-label="已有考试作答诊断复核">
    <div class="diagnosis-toolbar">
      <h2>作答诊断复核</h2>
      <TCheckbox v-model="onlyPending" :disabled="busy || savedAwaitingReload">只看待处理</TCheckbox>
      <AppButton variant="secondary" :disabled="busy" @click="run(load)">刷新结果</AppButton>
      <RouterLink :to="`/sessions/${sessionId}/import`">查看或校正答题卡</RouterLink>
    </div>
    <p>填空按题或题组合计核对，解答题只核对判定点。确认诊断保留原成绩，不发送模型请求。</p>
    <FeedbackBanner v-if="error && data.total" tone="error" :description="error" />
    <FeedbackBanner v-if="notice" tone="info" :description="notice" dismissible @dismiss="notice = ''" />
    <StatePanel v-if="busy && !data.total" kind="loading" title="正在读取作答诊断" />
    <StatePanel v-else-if="error && !data.total" kind="error" title="作答诊断读取失败" :description="error"
      retry-label="重新加载" @retry="run(load)" />
    <StatePanel v-else-if="!data.total" kind="empty" title="还没有作答诊断" description="上传答题卡不会自动生成作答诊断。已上传的答题卡可从上方“查看或校正答题卡”进入导入成绩页查看。" />
    <template v-else>
      <StatePanel v-if="!rows.length" role="group" kind="empty" title="本页没有待处理的诊断">
        <template #actions><AppButton :disabled="busy" @click="onlyPending = false">查看本页全部诊断</AppButton></template>
      </StatePanel>
      <div v-else class="diagnosis-layout">
        <nav ref="nav" class="diagnosis-nav" aria-label="选择学生与题目">
          <button v-for="row in rows" :key="`${row.student_id}-${row.question_id}`" type="button"
            :aria-current="selected === row ? 'true' : undefined" :disabled="busy || savedAwaitingReload" @click="select(row)">
            {{ formatClassName(row.class_name) }} {{ row.student_name }} · 第 {{ row.question_id.replace(/^Q/, '') }} 题
            <small>{{ states[row.state] ?? row.state }}{{ row.usable ? '' : ' · 暂不用于学情' }}<strong v-if="selected === row ? dirty : edits.has(rowKey(row))"> · 未保存</strong></small>
          </button>
        </nav>
        <div v-if="selected && draft" class="diagnosis-content">
          <h3>{{ selected.student_name }} · 第 {{ selected.question_id.replace(/^Q/, '') }} 题</h3>
          <p v-if="selected.review_reason">{{ selected.review_reason }}</p>
          <div v-for="check in selectedChecks" :key="check.scope_id" class="diagnosis-check">
            <p>{{ check.question_ids.join('、') }}：人工合计 {{ check.official_score ?? '未知' }} 分；核对合计 {{ check.check_score ?? '未知' }} 分；差值 {{ check.difference ?? '未知' }} 分。</p>
            <p>请逐题核对本组答案。修改判定后保存，再确认仍存在的分差。</p>
            <AppButton variant="secondary" :disabled="busy || savedAwaitingReload" @click="acknowledge(check)">已核对本组，保留原成绩</AppButton>
          </div>
          <div class="diagnosis-columns">
            <div v-if="selected.source.length" class="diagnosis-image">
              <div class="diagnosis-toolbar">
                <label v-if="selected.source.length > 1">原卷页 <TSelect v-select-input :value="imagePage" @change="showPage(Number($event))" class="app-select"><TOption v-for="(_, index) in selected.source" :key="index" :value="index" :label="'第 ' + (index + 1) + ' 页'" /></TSelect></label>
                <label>缩放 <input v-model.number="zoom" type="range" min="50" max="250" aria-label="原图缩放"> {{ zoom }}%</label>
                <AppButton variant="ghost" size="small" :disabled="zoom === 100" @click="zoom = 100">适应宽度</AppButton>
              </div>
              <StatePanel v-if="imageFailed" kind="error" compact title="本页原卷加载失败" retry-label="重新加载原卷"
                @retry="imageFailed = false; retryImageKey++" />
              <div v-else ref="imageScroll" class="diagnosis-image-scroll"><div v-if="selected.source[imagePage]" class="diagnosis-image-canvas" :style="{ width: `${zoom}%` }">
                <img :key="`${selected.source[imagePage]!.id}-${retryImageKey}`" @error="imageFailed = true"
                  :width="selected.source[imagePage]!.width" :height="selected.source[imagePage]!.height"
                  :src="`/api/sessions/${sessionId}/score-import/cards/${selected.source[imagePage]!.id}/image`" alt="本题学生原卷，可用缩放检查笔迹">
                <svg v-if="activeBox" :viewBox="`0 0 ${selected.source[imagePage]!.width} ${selected.source[imagePage]!.height}`" aria-hidden="true"><rect :x="activeBox[0]" :y="activeBox[1]" :width="activeBox[2]! - activeBox[0]!" :height="activeBox[3]! - activeBox[1]!" fill="none" stroke="var(--color-warning)" stroke-width="3" /></svg>
              </div></div>
            </div>
            <StatePanel v-else role="group" kind="empty" title="本题没有可查看的原卷" description="可到答题卡页面查看上传和关联情况。" compact />
            <div ref="editor" class="diagnosis-editor">
              <label>识别作答 <textarea v-model="draft.recognized_answer" class="app-input" rows="4" :disabled="busy || !canConfirm" /></label>
              <details v-if="selected.state === 'confirmed' && selected.candidate"><summary>查看本次模型原候选</summary>
                <p>{{ selected.candidate.recognized_answer }}</p>
                <p v-for="point in selected.candidate.points ?? []" :key="point.evidence_point_id">{{ pointNames[point.evidence_point_id] ?? point.evidence_point_id }}：{{ pointStates[point.state] }}。{{ point.evidence }}</p>
                <p v-if="selected.candidate.is_correct !== undefined">原候选：{{ selected.candidate.is_correct === true ? '正确' : selected.candidate.is_correct === false ? '错误' : '未知' }}</p>
              </details>
              <label v-if="!draft.points.length">作答判定 <TSelect v-select-input :value="draft.is_correct ?? ''" @change="draft.is_correct = typeof $event === 'boolean' ? $event : null; beforeUnknown = null" class="app-select" :disabled="busy || !canConfirm"><TOption :value="true" label="正确" /><TOption :value="false" label="错误" /><TOption value="" label="未知" /></TSelect></label>
              <div v-for="point in draft.points" :key="point.evidence_point_id" class="diagnosis-point">
                <strong>{{ pointNames[point.evidence_point_id] ?? point.evidence_point_id }}</strong>
                <label>达成状态 <TSelect v-select-input v-model="point.state" @change="beforeUnknown = null" class="app-select" :disabled="busy || !canConfirm"><TOption v-for="(label, value) in pointStates" :key="value" :value="value" :label="(label)" /></TSelect></label>
                <label>错误类型 <TSelect v-select-input v-model="point.error_kind" @change="beforeUnknown = null" class="app-select" :disabled="busy || !canConfirm"><TOption value="none" label="无" /><TOption value="independent" label="独立错误" /><TOption value="carried" label="前面错误导致" /><TOption value="blank" label="空白" /></TSelect></label>
                <label v-if="point.error_kind === 'carried'">导致本步错误的前置点 <TSelect v-select-input v-model="point.depends_on" multiple class="app-select" :disabled="busy || !canConfirm"><TOption v-for="pid in criteriaPoints.find(p => p.evidence_point_id === point.evidence_point_id)?.depends_on ?? []" :key="pid" :value="pid" :label="pointNames[pid] ?? pid" /></TSelect></label>
                <label>原卷依据 <textarea v-model="point.evidence" class="app-input" rows="2" :disabled="busy || !canConfirm" /></label>
                <AppButton v-if="point.page && selected.source[point.page - 1]" size="small" @click="showPage(point.page - 1, point.bbox)">查看证据所在页</AppButton>
              </div>
            </div>
          </div>
          <div class="diagnosis-toolbar diagnosis-actions">
            <AppButton v-if="canRecover" variant="secondary" :disabled="busy || savedAwaitingReload" @click="recover">接收已有返回（免费）</AppButton>
            <AppButton variant="secondary" :disabled="busy || savedAwaitingReload || selected.state === 'running'" @click="retry">重新诊断本题…</AppButton>
            <span>{{ dirty ? '未保存' : '' }}</span>
            <AppButton v-if="beforeUnknown" :disabled="busy || !canConfirm" @click="undoUnknown">撤销设为未知</AppButton>
            <AppButton v-else variant="secondary" :disabled="busy || !canConfirm" @click="unknown">设为未知</AppButton>
            <AppButton variant="primary" :disabled="busy || !canConfirm" @click="save">确认诊断</AppButton>
          </div>
        </div>
      </div>
      <div v-if="data.total > 50" class="diagnosis-toolbar">
        <AppButton variant="secondary" :disabled="busy || savedAwaitingReload || offset === 0" @click="run(() => load(offset - 50))">上一页</AppButton>
        <span>第 {{ Math.floor(offset / 50) + 1 }} 页 · 共 {{ data.total }} 条诊断</span>
        <AppButton variant="secondary" :disabled="busy || savedAwaitingReload || offset + 50 >= data.total" @click="run(() => load(offset + 50))">下一页</AppButton>
      </div>
    </template>
  </section>
</template>
<style scoped>
.import-diagnosis { margin: var(--page-inset-top) var(--page-inset-x) var(--page-inset-bottom); overflow-wrap: anywhere; }
.import-diagnosis > p { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.import-diagnosis > .feedback-banner { margin-top: var(--space-2); }
.diagnosis-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-3); margin-block: var(--space-2); }
.diagnosis-toolbar h2, .diagnosis-content h3 { margin: 0; font-size: var(--font-size-body); font-weight: var(--font-weight-semibold); }
.diagnosis-toolbar a { margin-inline-start: auto; color: var(--color-accent); }
.diagnosis-toolbar > label:has(> .app-select) { display: inline-flex; align-items: center; gap: var(--space-2); white-space: nowrap; }
.diagnosis-layout { display: grid; grid-template-columns: minmax(12rem, 17rem) minmax(0, 1fr); gap: var(--space-4); margin-top: var(--space-3); }
.diagnosis-content, .diagnosis-image, .diagnosis-editor { min-width: 0; }
.diagnosis-nav { max-height: max(18rem, 100dvh - 17rem); overflow: auto; }
.diagnosis-nav button { display: block; width: 100%; padding: var(--space-3); text-align: left; border-bottom: 1px solid var(--color-border-default); }
.diagnosis-nav button:hover { background: var(--color-bg-subtle); }
.diagnosis-nav button[aria-current=true] { background: var(--color-bg-surface); font-weight: var(--font-weight-semibold); box-shadow: inset 3px 0 var(--color-accent); }
.diagnosis-nav small { display: block; margin-top: var(--space-1); color: var(--color-text-secondary); }
.diagnosis-nav strong { color: var(--color-warning); }
.diagnosis-columns { display: grid; grid-template-columns: minmax(0, 3fr) minmax(15rem, 2fr); gap: var(--space-4); }
.diagnosis-image-scroll, .diagnosis-editor { overflow: auto; max-height: max(14rem, 100dvh - 24rem); background: var(--color-bg-surface); }
.diagnosis-editor { max-height: max(17rem, 100dvh - 21rem); padding: 0 var(--space-3); }
.diagnosis-actions > span { margin-inline-start: auto; color: var(--color-text-secondary); }
.diagnosis-image .app-select { width: 7rem; }
.diagnosis-image input { vertical-align: middle; }
.diagnosis-image label { font-size: var(--font-size-dense); }
.diagnosis-editor textarea { min-width: 0; width: 100%; resize: vertical; }
.diagnosis-content > p { margin: var(--space-1) 0; font-size: var(--font-size-dense); }
.diagnosis-image-canvas { position: relative; }
.diagnosis-image img { display: block; width: 100%; height: auto; }
.diagnosis-image svg { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
.diagnosis-editor label { display: grid; gap: var(--space-2); margin-block: var(--space-2); }
.diagnosis-point { border-block-end: 1px solid var(--color-border-default); padding-block: var(--space-3); }
.diagnosis-check { border: 1px solid var(--color-border-default); padding: var(--space-3); margin-block: var(--space-3); }
@media (max-width: 1000px) { .diagnosis-columns { grid-template-columns: 1fr; } }
@media (max-width: 650px) { .diagnosis-layout { grid-template-columns: 1fr; } .diagnosis-nav { max-height: 15rem; } }
</style>
