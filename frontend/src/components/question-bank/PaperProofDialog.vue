<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { ArrowLeft, Check, ChevronLeft, ChevronRight, CircleCheck, Undo2, Minus, Plus, TriangleAlert } from '@lucide/vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { ApiError } from '../../api/errors'
import { getProof, getOriginal, reread, saveProof, type Proof, type Original, type ProofQuestion } from '../../api/paper-proof'
import { usePaperImport } from '../../stores/paper-import'
import { useConfirm } from '../../composables/useConfirm'

const props = defineProps<{ paperId: number; fromBatch: boolean }>()
const emit = defineEmits<{ close: [back: boolean] }>()
const batch = usePaperImport()
const { confirm } = useConfirm()
const paper = ref<Proof>()
const original = ref<Original>()
const page = ref(1)
const zoom = ref(100)
const loading = ref(true)
const sourceFailed = ref(false)
const problem = ref('')
const saving = ref(false)
const changingStructure = ref(false)
const index = ref(0)
const current = computed(() => paper.value?.questions[index.value])
const issueIndex = ref(-1)
const issue = computed(() => paper.value?.issues[issueIndex.value])
const left = ref<HTMLElement>()
const right = ref<HTMLElement>()
const linked = ref(true)
const stem = ref('')
const answer = ref('')
const explanation = ref('')
const divider = ref('')
const fullAnswer = computed(() => explanation.value || divider.value
  ? answer.value + (divider.value || '\n【解析】') + explanation.value : answer.value)
const dirty = computed(() => current.value && (stem.value !== current.value.stem || fullAnswer.value !== current.value.answer))
const undo = ref<{ stem: string; answer: string; number: string }>()
const panel = ref<'' | 'add' | 'split' | 'renumber'>('')
const newNumber = ref('')
const newStem = ref('')
const newAnswer = ref('')
const kind = ref('解答题')
const selectedImage = ref<number | null>(null)
const pictureInput = ref<HTMLInputElement>()
const draftBox = ref<HTMLTextAreaElement>()
const suggestionBox = ref<HTMLTextAreaElement>()
const suggestion = ref('')
const reading = ref(false)
const readStatus = ref('')
let readToken = 0
function dismissSuggestion() {
  readToken++
  reading.value = false
  readStatus.value = ''
  suggestion.value = ''
}
async function suggest(image?: number) {
  if (!paper.value || reading.value) return
  const token = ++readToken
  const pageMode = image === undefined
  const label = pageMode ? '第 ' + page.value + ' 页' : '图 ' + (image + 1)
  const query = pageMode ? 'page=' + page.value : 'question=' + current.value?.id + '&image=' + image
  reading.value = true
  suggestion.value = ''
  readStatus.value = '本机正在识别' + label + '，原题不变…'
  right.value?.scrollTo({ top: 0 })
  try {
    const text = await reread(paper.value.id, query)
    if (token !== readToken) return
    suggestion.value = text
    readStatus.value = text ? label + ' · 选中要用的文字，可复制到答案或插入题干' : '未读到文字，原题未改动'
  } catch {
    if (token === readToken) readStatus.value = '本机识别未完成，可重试或直接修改题面。'
  } finally {
    if (token === readToken) reading.value = false
  }
}
function insertSuggestion() {
  const draft = draftBox.value
  const candidate = suggestionBox.value
  if (!draft || !candidate) return
  const fragment = candidate.value.slice(candidate.selectionStart, candidate.selectionEnd)
  if (!fragment.trim()) {
    readStatus.value = '请在识别稿中选中需要插入的部分'
    return
  }
  const at = draft.selectionStart
  stem.value = stem.value.slice(0, at) + fragment + stem.value.slice(at)
  schedule()
  dismissSuggestion()
  void nextTick(() => { draft.focus(); draft.setSelectionRange(at + fragment.length, at + fragment.length) })
}
let timer: ReturnType<typeof setTimeout> | undefined
let flight: Promise<boolean> | undefined
let generation = 0
const others = computed(() => props.fromBatch ? batch.results.filter(r => r.imported && r.paper !== paper.value?.id && r.issues) : [])
const checked = ref(new Set<number>())

function setDraft(q?: Pick<ProofQuestion, 'stem' | 'answer'>) {
  stem.value = q?.stem ?? ''
  const text = q?.answer ?? ''
  const split = /\s*【(?:解析|详解|分析)】/.exec(text)
  divider.value = split?.[0] ?? ''
  answer.value = split ? text.slice(0, split.index) : text
  explanation.value = split ? text.slice(split.index + split[0].length) : ''
}
function locate() {
  if (!linked.value) return
  const view = original.value
  if (view?.kind === 'pdf') {
    const target = issue.value?.page || current.value?.page
    if (target && target <= view.pages) page.value = target
    left.value?.scrollTo({ top: 0 })
  } else if (view?.kind === 'docx') {
    const n = current.value?.number
    const i = view.lines.findIndex(line => /^\s*(?:第\s*)?(\d+)\s*[.．、题]/.exec(line.text)?.[1] === n)
    if (i >= 0) left.value?.querySelectorAll('p')[i]?.scrollIntoView({ block: 'start' })
  }
}
function focusQuestion(i: number, hint?: number) {
  dismissSuggestion()
  index.value = Math.max(0, i)
  issueIndex.value = hint ?? paper.value?.issues.findIndex(x => x.number === current.value?.number) ?? -1
  panel.value = ''
  undo.value = undefined
  setDraft(current.value)
  right.value?.scrollTo({ top: 0 })
  void nextTick(locate)
}
function atIssue(i: number) {
  const data = paper.value!
  const target = data.issues[i]
  const ix = data.questions.findIndex(q => target?.number ? q.number === target.number : target?.page && q.page === target.page)
  focusQuestion(ix < 0 ? 0 : ix, target ? i : -1)
}
async function load(id: number) {
  const token = ++generation
  loading.value = true
  problem.value = ''
  original.value = undefined
  sourceFailed.value = false
  page.value = 1
  try {
    const result = await getProof(id)
    if (generation !== token) return
    paper.value = result
    batch.remaining[result.id] = result.issues.length
    loading.value = false
    atIssue(0)
    if (result.source) {
      try {
        const source = await getOriginal(id)
        if (generation !== token) return
        original.value = source
        await nextTick()
        locate()
      } catch { if (generation === token) sourceFailed.value = true }
    }
  } catch {
    loading.value = false
    paper.value = undefined
    problem.value = '暂时无法读取这份试卷，请返回试卷库重试。'
  }
}
function schedule() {
  clearTimeout(timer)
  timer = setTimeout(() => void flush(), 900)
}
async function write(action: string, fields: Record<string, unknown> = {}) {
  const before = paper.value!
  saving.value = true
  changingStructure.value = action !== 'edit'
  problem.value = ''
  try {
    const result = await saveProof(before, { action, id: current.value?.id, number: current.value?.number, ...fields })
    paper.value = result
    batch.remaining[result.id] = result.issues.length
    if (!result.issues.length) checked.value.add(result.id)
    return true
  } catch (error) {
    problem.value = error instanceof ApiError && error.status === 409
      ? '另一处已更新这份试卷。请复制需要保留的文字，再关闭重开。'
      : '未确认保存成功。请核对题号、内容或配图后重试，当前输入已保留。'
    return false
  } finally { saving.value = false; changingStructure.value = false }
}
async function saveText() {
  while (dirty.value && current.value) {
    const before = current.value
    if (!stem.value.trim()) { problem.value = '请补全题干后再保存。'; return false }
    const change = { stem: stem.value.trim(), answer: fullAnswer.value.trim() }
    const textBefore = stem.value
    const answerBefore = fullAnswer.value
    if (!await write('edit', change)) return false
    undo.value = { stem: before.stem, answer: before.answer, number: before.number }
    if (textBefore === stem.value && answerBefore === fullAnswer.value) setDraft(current.value)
  }
  return true
}
async function flush(): Promise<boolean> {
  clearTimeout(timer)
  if (flight) return flight
  if (saving.value) return false
  if (!dirty.value) return true
  flight = saveText().finally(() => { flight = undefined })
  return flight
}
async function go(i: number) {
  if (await flush()) focusQuestion(i)
}
async function close(back: boolean) {
  if (await flush()) emit('close', back)
}
onBeforeRouteLeave(() => flush())
async function undoEdit() {
  clearTimeout(timer)
  if (dirty.value) { setDraft(current.value); problem.value = ''; return }
  if (!undo.value || undo.value.number !== current.value?.number) return
  setDraft(undo.value)
  if (await flush()) undo.value = undefined
}
async function nextIssue(resolve = false) {
  if (!await flush() || !paper.value) return
  const i = issueIndex.value
  if (resolve && !await write('resolve', { issue: i })) return
  const size = paper.value.issues.length
  if (size && (resolve || i + 1 < size)) { atIssue(resolve ? Math.min(i, size - 1) : i + 1); return }
  const next = others.value.find(row => !checked.value.has(row.paper))
  if (next) { checked.value.add(paper.value.id); await load(next.paper); return }
  if (size) atIssue(0)
  else focusQuestion(index.value)
}
function showTools(action: typeof panel.value) {
  panel.value = panel.value === action ? '' : action
  const used = new Set(paper.value?.questions.map(q => q.number))
  let n = (Number(current.value?.number) || 0) + 1
  while (used.has(String(n))) n++
  newNumber.value = String(n)
  newStem.value = ''
  newAnswer.value = ''
  if (panel.value === 'split') {
    const cursor = draftBox.value?.selectionStart || 0
    if (cursor > 0 && cursor < stem.value.length) newStem.value = stem.value.slice(cursor).trim()
  }
}
async function applyTool() {
  const action = panel.value
  const number = newNumber.value.trim()
  if (!/^[1-9]\d{0,4}$/.test(number) || paper.value?.questions.some(q => q.number === number)) {
    problem.value = '请填入尚未使用的正整数题号。'
    return
  }
  if (!await flush()) return
  const first = action === 'split' ? stem.value.slice(0, stem.value.lastIndexOf(newStem.value.trim())).trim() : ''
  if (action === 'split' && (!first || !newStem.value.trim() || !stem.value.trim().endsWith(newStem.value.trim()))) {
    problem.value = '请将光标放在需要拆开的位置，再点击拆题。'
    return
  }
  if (await write(action, { new_number: number, kind: kind.value, stem: action === 'split' ? first : newStem.value,
    answer: action === 'split' ? fullAnswer.value : newAnswer.value, second_stem: newStem.value, second_answer: newAnswer.value })) {
    focusQuestion(paper.value!.questions.findIndex(q => q.number === number))
  }
}
async function merge() {
  if (!await flush()) return
  const following = paper.value!.questions[index.value+1]
  if (following && await confirm({ title: '合并这两题？', message: `第 ${following.number} 题的题面和答案会并到第 ${current.value!.number} 题，原卷保留。`, confirmLabel: '合并' })
    && await write('merge')) focusQuestion(index.value)
}
function pickImage(i: number | null) {
  selectedImage.value = i
  pictureInput.value?.click()
}
async function replaceImage(event: Event) {
  const input = event.currentTarget as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !await flush()) return
  if (file.size > 8 * 1024 * 1024) { problem.value = '请选择 8 MB 以内的图片。'; return }
  const target = current.value
  const reader = new FileReader()
  reader.onload = async () => {
    if (current.value === target && await write('picture', { image: selectedImage.value, picture: String(reader.result).split(',')[1] })) {
      focusQuestion(index.value)
    }
  }
  reader.readAsDataURL(file)
}
onMounted(() => void load(props.paperId))
function protectDraft(event: BeforeUnloadEvent) {
  if (!dirty.value && !saving.value) return
  event.preventDefault()
  event.returnValue = true
}
onMounted(() => window.addEventListener('beforeunload', protectDraft))
onBeforeUnmount(() => {
  generation++
  readToken++
  clearTimeout(timer)
  window.removeEventListener('beforeunload', protectDraft)
})
</script>

<template>
  <AppDialog open title="原卷对照" layout="fullscreen" class="paper-proof" :close-on-outside="false" @update:open="v => { if (!v) close(false) }">
    <template #header-extra>
      <strong class="proof-title">{{ paper?.title }}</strong>
      <span v-if="paper" class="proof-ok"><CircleCheck :size="16" /> 已入库 · {{ paper.questions.length }} 题</span>
      <span v-if="paper?.issues.length" class="proof-hint">{{ paper.issues.length }} 处疑点</span>
      <small v-if="paper?.info">{{ paper.info }}</small>
    </template>
    <div v-if="loading" class="placeholder">正在打开试卷…</div>
    <div v-else-if="!paper" class="placeholder" role="alert">{{ problem }}</div>
    <div v-else class="proof-layout">
      <section class="proof-col">
        <header>
          <strong>原卷</strong>
          <span v-if="original?.kind === 'docx'">Word 原文 · 流式预览</span>
          <template v-if="original?.kind === 'pdf'">
            <AppButton size="small" variant="ghost" aria-label="上一页" :disabled="page <= 1" @click="page--; left?.scrollTo({top:0})"><ChevronLeft :size="16" /></AppButton>
            <span>第 {{ page }} / {{ original.pages }} 页</span>
            <AppButton size="small" variant="ghost" aria-label="下一页" :disabled="page >= original.pages" @click="page++; left?.scrollTo({top:0})"><ChevronRight :size="16" /></AppButton>
            <AppButton size="small" variant="ghost" :disabled="reading" @click="suggest()">本机识别此页</AppButton>
          </template>
          <div class="spacer" />
          <AppButton size="small" variant="ghost" aria-label="缩小" :disabled="zoom <= 60" @click="zoom -= 20"><Minus :size="15" /></AppButton>
          <button class="zoom" type="button" @click="zoom = 100">{{ zoom }}%</button>
          <AppButton size="small" variant="ghost" aria-label="放大" :disabled="zoom >= 220" @click="zoom += 20"><Plus :size="15" /></AppButton>
          <label><input v-model="linked" type="checkbox" @change="nextTick(locate)"> 联动定位</label>
        </header>
        <div ref="left" class="source-scroll">
          <div v-if="sourceFailed || !paper.source" class="placeholder">未找到可预览的原卷，仍可编辑右侧题目。</div>
          <div v-else-if="!original" class="placeholder">正在读取原卷…</div>
          <img v-else-if="original.kind === 'pdf'" :key="page" class="original-page" :style="{ width: zoom + '%' }"
            :src="`/api/question-bank/papers/${paper.id}/original?page=${page}`" :alt="`原卷第 ${page} 页`" @error="sourceFailed = true">
          <article v-else class="original-page word-text" :style="{ width: zoom + '%', fontSize: zoom * .17 + 'px' }">
            <p v-for="(line, i) in original.lines" :key="i">
              <template v-for="(part,j) in line.text.split(/【图(\d+)】/)" :key="j">
                <img v-if="j % 2 && line.images[Number(part)-1]" :src="'data:image/png;base64,' + line.images[Number(part)-1]" alt="原卷配图或公式">
                <template v-else>{{ j % 2 ? '【图' + part + '】' : part }}</template>
              </template>
            </p>
          </article>
        </div>
      </section>
      <section class="proof-col">
        <header>
          <strong>提取结果</strong>
          <span>点击文字直接修改</span>
          <div class="spacer" />
          <span role="status" :class="{ 'proof-ok': !saving && !dirty }">{{ saving ? '正在保存…' : dirty ? '尚未保存' : '已自动保存' }}</span>
          <AppButton size="small" variant="ghost" :disabled="(!undo && !dirty) || saving" @click="undoEdit"><Undo2 :size="15" /> 撤销</AppButton>
        </header>
        <nav class="proof-nums" aria-label="选择校对题号">
          <button v-for="(q,i) in paper.questions" :key="q.number" type="button" :class="{ flagged: paper.issues.some(x => x.number === q.number) }"
            :aria-current="i === index" :aria-label="`校对第 ${q.number} 题`" @click="go(i)">{{ q.number }}</button>
        </nav>
        <div v-if="problem" role="alert" class="proof-error">{{ problem }}
          <AppButton v-if="dirty" size="small" @click="flush()">重试保存</AppButton>
          <AppButton v-if="dirty" size="small" @click="setDraft(current); problem = ''">放弃本次输入</AppButton>
        </div>
        <div ref="right" class="edit-scroll">
          <div v-if="readStatus" class="proof-tools">
            <span role="status">{{ readStatus }}</span>
            <textarea v-if="suggestion" ref="suggestionBox" v-model="suggestion" aria-label="本机识别稿" />
            <AppButton v-if="suggestion && current" size="small" :disabled="changingStructure" @click="insertSuggestion">插入题干光标处</AppButton>
            <AppButton size="small" variant="ghost" @click="dismissSuggestion">收起</AppButton>
          </div>
          <div v-if="issue" class="issue-bar">
            <TriangleAlert :size="17" /><span>{{ issue.message }}</span>
            <AppButton size="small" :disabled="saving" @click="nextIssue(true)"><Check :size="15" />已核对</AppButton>
          </div>
          <div class="proof-actions">
            <strong v-if="current">第 {{ current.number }} 题</strong><span>{{ current?.type }}</span>
            <div class="spacer" />
            <AppButton size="small" variant="ghost" @click="showTools('add')">补题</AppButton>
            <AppButton v-if="current" size="small" variant="ghost" @click="showTools('renumber')">改题号</AppButton>
            <AppButton v-if="current" size="small" variant="ghost" @click="showTools('split')">拆题</AppButton>
            <AppButton v-if="index+1 < paper.questions.length" size="small" variant="ghost" @click="merge">与下题合并</AppButton>
            <AppButton v-if="current" size="small" variant="ghost" @click="pickImage(null)">添图</AppButton>
            <input ref="pictureInput" type="file" hidden accept="image/png,image/jpeg,image/webp" @change="replaceImage">
          </div>
          <div v-if="panel" class="proof-tools">
            <label>新题号 <input v-model="newNumber" inputmode="numeric"></label>
            <select v-if="panel === 'add'" v-model="kind" aria-label="新题题型"><option>选择题</option><option>填空题</option><option>解答题</option></select>
            <small v-if="panel === 'split'">在原题题干中点击拆分位置，再点「从光标处拆分」。下方预览将移入新题的文字。</small>
            <AppButton v-if="panel === 'split'" size="small" @click="newStem = stem.slice(draftBox?.selectionStart || 0).trim()">从光标处拆分</AppButton>
            <template v-if="panel !== 'renumber'">
              <textarea v-model="newStem" :readonly="panel === 'split'" aria-label="新增题干" placeholder="新题题干" />
              <textarea v-model="newAnswer" aria-label="新增答案" placeholder="新题答案（选填）" />
            </template>
            <AppButton size="small" variant="primary" :disabled="saving" @click="applyTool">保存{{ panel === 'renumber' ? '题号' : '新题' }}</AppButton>
            <AppButton size="small" @click="panel = ''">取消</AppButton>
          </div>
          <template v-if="current">
            <label class="edit-label">题干与选项
              <textarea ref="draftBox" v-model="stem" :readonly="changingStructure" :rows="Math.max(4, stem.split('\n').length + 1)" @input="schedule" />
            </label>
            <div v-if="current.images" class="figures">
              <figure v-for="n in current.images" :key="n">
                <img :src="`/api/question-bank/questions/${current.id}/assets/${n-1}?v=${paper.revision}`" :alt="`配图 ${n}`">
                <figcaption>图 {{ n }} <AppButton size="small" variant="ghost" @click="pickImage(n-1)">换图</AppButton>
                  <AppButton size="small" variant="ghost" :disabled="reading" @click="suggest(n-1)">本机识别此图</AppButton>
                </figcaption>
              </figure>
            </div>
            <label class="edit-label">参考答案
              <textarea v-model="answer" :readonly="changingStructure" :rows="Math.max(1, answer.split('\n').length)" placeholder="可留空" @input="schedule" />
            </label>
            <label class="edit-label">解析
              <textarea v-model="explanation" :readonly="changingStructure" :rows="Math.max(2, explanation.split('\n').length)" placeholder="补充解析（选填）" @input="schedule" />
            </label>
          </template>
        </div>
      </section>
    </div>
    <template #footer>
      <div class="proof-footer">
        <AppButton v-if="fromBatch" variant="ghost" @click="close(true)"><ArrowLeft :size="16" /> 返回导入结果</AppButton>
        <span v-if="paper?.issues.length">疑点仅供参考，无需逐题确认</span>
        <div class="spacer" />
        <AppButton v-if="paper?.issues.length || others.some(row => !checked.has(row.paper))" @click="nextIssue()">下一处疑点 <ChevronRight :size="15" /></AppButton>
        <AppButton variant="primary" @click="close(false)">返回试卷库</AppButton>
      </div>
    </template>
  </AppDialog>
</template>
<style scoped>
.proof-title { min-width: 0; max-width: 38vw; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.proof-ok, .proof-hint, .proof-actions, .proof-col header, .proof-footer, .issue-bar { display: flex; align-items: center; gap: 9px; }
.proof-title, .proof-ok, .proof-hint, .proof-layout, .proof-footer { font-size: var(--font-size-dense); }
.proof-ok { color: var(--color-success, #147759); }
.proof-hint, .issue-bar { color: var(--color-warning, #965307); }
.proof-layout { height: 100%; min-height: 0; padding: 4px 20px 12px; display: grid; grid-template-columns: 1fr 1fr; gap: 16px; color: var(--color-text-secondary); }
.proof-col { min-width: 0; min-height: 0; display: flex; flex-direction: column; border: 1px solid var(--color-border); border-radius: 12px; overflow: hidden; }
.proof-col header { min-height: 52px; padding: 0 16px; border-bottom: 1px solid var(--color-border); }
.proof-col:first-child header { gap: 5px; white-space: nowrap; }
.proof-col:first-child header :deep(button[aria-label]) { min-width: 30px; width: 30px; padding-inline: 5px; }
.proof-col strong { font-size: var(--font-size-body, 16px); color: var(--color-text); }
.proof-col label { display: flex; gap: 6px; align-items: center; }
.proof-col input { accent-color: var(--color-accent); }
.spacer { flex: 1; }
.zoom { cursor: pointer; font-variant-numeric: tabular-nums; }
.source-scroll, .edit-scroll { flex: 1; min-height: 0; overflow: auto; padding: 20px; }
.source-scroll { background: var(--color-bg, #f5f6fb); }
.original-page { margin: auto; display: block; max-width: none; box-shadow: 0 2px 10px #20243d17; background: white; }
.word-text { padding: 6%; color: #20243d; line-height: 1.9; font-family: 'SimSun', serif; }
.word-text p { margin: 0 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; scroll-margin-top: 38px; }
.word-text img { display: inline-block; vertical-align: middle; max-width: 100%; height: auto; }
.proof-nums { padding: 12px 16px; display: flex; flex-wrap: wrap; gap: 7px; border-bottom: 1px solid var(--color-border); max-height: 132px; overflow: auto; }
.proof-nums button { position: relative; cursor: pointer; min-width: 34px; height: 32px; padding: 0 8px; border-radius: 7px; background: var(--secondary); }
.proof-nums button:hover { color: var(--color-accent); }
.proof-nums button[aria-current=true] { background: var(--color-accent); color: white; }
.flagged::after { content: ''; width: 8px; height: 8px; border-radius: 50%; background: #d9831a; position: absolute; right: -2px; top: -2px; }
.issue-bar, .proof-error, .proof-tools { padding: 12px; border-radius: 8px; background: #fff6e7; line-height: 1.6; margin-bottom: 14px; }
.issue-bar span { flex: 1; }
.proof-error { color: var(--color-danger, #b33232); margin: 8px; }
.proof-tools { display: flex; gap: 10px; background: var(--secondary); flex-wrap: wrap; }
.proof-tools input, .proof-tools select { width: 100px; background: white; padding: 6px; }
.proof-tools textarea[aria-label="本机识别稿"] { max-height: 220px; overflow-y: auto; }
.proof-col .edit-label { align-items: stretch; flex-direction: column; margin-top: 16px; font-weight: 600; }
.proof-col textarea { width: 100%; background: var(--color-bg, #f5f6fb); color: var(--color-text); border-radius: 8px; font-size: 16px; font-weight: 400; line-height: 1.8; padding: 10px 14px; resize: vertical; border: 1px solid transparent; field-sizing: content; min-height: 52px; }
.proof-col textarea:hover, .proof-col textarea:focus { border-color: var(--color-accent); background: white; outline: none; }
.proof-actions { margin-bottom: 12px; }
.figures { display: flex; gap: 12px; flex-wrap: wrap; }
.figures figure { margin: 12px 0 0; }
.figures img { max-width: 100%; max-height: 220px; }
.proof-footer { width: 100%; color: var(--color-text-secondary); }
.placeholder { padding: 32px; text-align: center; color: var(--color-text-secondary); }
</style>
