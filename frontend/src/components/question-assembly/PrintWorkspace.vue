<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, CheckCheck, GripVertical, Settings2, Trash2 } from '@lucide/vue'
import { useAssemblyStore } from '../../stores/assembly'
import type { AssemblyLayoutMode, AssemblyQuestion } from '../../api/assembly'
import { canonicalTypeGroup, useSheetSections, type SheetSection } from './assembly-sheet'
import { defaults, item, lineCounts, outlineText, type Edition, type PrintFigure } from './print-model'
import { useAssemblyEdits } from './assembly-edits'
import PrintDialog from './PrintDialog.vue'
import PrintPreview from './PrintPreview.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import PrintToolbar from './PrintToolbar.vue'
import '../../styles/assembly-print.css'

const store = useAssemblyStore()
const { edit: changeDraft, undo, undoLabel } = useAssemblyEdits()
const { sheetSections, editableSections } = useSheetSections()
const groups = computed(() => sheetSections.value.filter(g => g.questions.length || store.draft.layout_mode === 'sections'))
const all = computed(() => groups.value.flatMap(g => g.questions))
const numbers = computed(() => new Map(all.value.map((q, i) => [q.id, i + 1])))
const layout = computed(() => store.draft.print_layout ?? defaults())
const edition = ref<Edition>('student')
watch(() => layout.value.answer_sheet, enabled => {
  if (!enabled && edition.value === 'sheet') edition.value = 'student'
})
const selected = ref(0)
const active = computed(() => store.questionMap.get(selected.value))
const outlineWidth = ref(336)
const preview = ref<InstanceType<typeof PrintPreview>>()
const outline = ref<HTMLElement>()
const notice = ref('')
const panel = ref<'header' | 'item' | 'score' | 'fonts' | 'sections'>()
const targets = ref<AssemblyQuestion[]>([])
const grouped = computed(() => store.draft.layout_mode === 'grouped_by_type')
const settings = (q: AssemblyQuestion) => item(layout.value, q)
const sum = (qs: AssemblyQuestion[]) => Number(qs.reduce((n, q) => n + (settings(q).score ?? 0), 0).toFixed(1))
const issues = computed(() => {
  const flags = new Map<string, AssemblyQuestion[]>()
  for (const q of all.value) {
    const s = settings(q)
    const messages = []
    if (s.score === null) messages.push('未设分')
    if (!q.answer_text && !q.rich_content?.answer_blocks?.length) messages.push('缺答案')
    if (!s.checked_revision) messages.push('待核对')
    else if (s.checked_revision !== q.revision) messages.push('原题有修改')
    if (/\[\[IMAGE:/i.test(q.question_text) && !q.asset_urls.length) messages.push('缺图')
    for (const name of messages) {
      if (!flags.has(name)) flags.set(name, [])
      flags.get(name)!.push(q)
    }
  }
  return flags
})
const warnings = computed(() => [...issues.value].filter(([key]) => key !== '待核对')
  .map(([key, rows]) => rows.length + ' 题' + key))

function select(id: number, fromPaper = false) {
  selected.value = id
  outline.value?.querySelector<HTMLElement>('[data-item="' + id + '"]')?.scrollIntoView({ block: 'nearest' })
  if (!fromPaper) void preview.value?.locate(id)
}
function show(mode: NonNullable<typeof panel.value>, rows: AssemblyQuestion[] = []) {
  targets.value = rows
  panel.value = mode
}
function changeGrouping(event: Event) {
  const select = event.target as HTMLSelectElement
  const mode = select.value as AssemblyLayoutMode
  if (mode === 'sections' && !editableSections.value.length) {
    select.value = store.draft.layout_mode
    show('sections')
  } else {
    void store.updateSettings({ layout_mode: mode })
  }
}
function edit(id: number) {
  const q = store.questionMap.get(id)
  if (q) {
    selected.value = id
    show('item', [q])
  }
}
function cycle(rows: AssemblyQuestion[]) {
  const next = (rows.findIndex(q => q.id === selected.value) + 1) % rows.length
  select(rows[next]!.id)
}
watch(numbers, value => { if (!value.has(selected.value)) selected.value = 0 })
function lines(q: AssemblyQuestion, event: Event) {
  const next = { ...settings(q), lines: Number((event.target as HTMLSelectElement).value) }
  void changeDraft('调整留白', () => store.updateSettings({ print_layout: { ...layout.value, items: { ...layout.value.items, [q.id]: next } } }))
}
function resizeFigure(figure: PrintFigure, scale: number) {
  const q = store.questionMap.get(figure.id)
  if (!q || !numbers.value.has(q.id) || store.saveState !== 'idle') return
  const options = figure.kind === 'options'
  const next = { ...settings(q), [options ? 'option_scale' : 'scale']: scale }
  select(q.id, true)
  void changeDraft(options ? '缩放选项图' : '缩放配图', () => store.updateSettings({
    print_layout: { ...layout.value, items: { ...layout.value.items, [q.id]: next } },
  }))
}
function move(q: AssemblyQuestion, g: SheetSection, i: number, offset: number) {
  const to = g.questions[i + offset]
  if (to) void changeDraft('调序', () => store.moveQuestionToSlot(q.id, store.draft.layout_mode === 'sections' ? g.id : '', to.id, offset < 0 ? 'before' : 'after'))
}
function drop(e: DragEvent, before?: AssemblyQuestion, group?: SheetSection) {
  const id = Number(e.dataTransfer?.getData('application/x-paper-row'))
  if (!id || before?.id === id) return
  if (before && grouped.value && canonicalTypeGroup(store.questionMap.get(id)?.question_type) !== group?.type) {
    notice.value = '按题型分组时，只能在同组内拖动。关闭分组即可跨题型调序。'
    return
  }
  const section = store.draft.layout_mode === 'sections' ? group?.id : ''
  if (section === undefined) return
  const after = before && e.clientY > (e.currentTarget as HTMLElement).getBoundingClientRect().top +
    (e.currentTarget as HTMLElement).offsetHeight / 2
  void changeDraft('调序', () => store.moveQuestionToSlot(id, section, before?.id ?? null, after ? 'after' : 'before'))
}
function resize(e: PointerEvent) {
  const target = e.currentTarget as HTMLElement
  const start = outlineWidth.value
  const max = Math.max(284, (target.parentElement?.clientWidth ?? 1000) - 510)
  target.setPointerCapture(e.pointerId)
  target.onpointermove = ev => {
    outlineWidth.value = Math.min(max, Math.max(284, start + ev.clientX - e.clientX))
  }
  target.onlostpointercapture = () => { target.onpointermove = null }
}
</script>
<template>
  <div class="pw" aria-label="试卷排版">
    <PrintToolbar :layout="layout" :edition="edition" :warnings="warnings" :unchecked="issues.get('待核对')?.length ?? 0"
      @setup="show($event)" @edition="edition = $event" />
    <div v-if="notice" class="pw-warning">{{ notice }} <button @click="notice = ''">知道了</button></div>
    <div class="pw-body" :style="{ '--outline': outlineWidth + 'px' }">
      <section class="pw-outline" @dragover.prevent @drop.prevent="drop($event)">
        <header class="pw-row"><strong>试卷大纲</strong><span>{{ store.selectedQuestionCount }} 题 · {{ sum(all) }} 分</span>
          <span class="pw-grow" />
          <select :value="store.draft.layout_mode" aria-label="分组方式" @change="changeGrouping">
            <option value="grouped_by_type">按题型</option><option value="sequential">自由排序</option>
            <option value="sections">自定义分节</option>
          </select>
        </header>
        <div v-if="issues.size" class="pw-flags"><button v-for="[label, rows] in issues" :key="label" @click="cycle(rows)">{{ label }} {{ rows.length }}</button></div>
        <div ref="outline" class="pw-scroll">
          <p v-if="store.questionsState === 'error'">题目读取失败。<button @click="store.loadQuestions(true)">重试</button></p>
          <p v-else-if="!store.selectedQuestionCount">已加入的题目会按卷面顺序列在这里。</p>
          <p v-for="id in store.missingQuestionIds" :key="id">题目已不可用 <button @click="store.removeQuestion(id)">移除</button></p>
          <template v-for="g in groups" :key="g.id">
            <div class="pw-group pw-row" @drop.stop.prevent="drop($event, undefined, g)">
              <strong>{{ g.title }}</strong><span>{{ g.questions.length }} 题 · {{ sum(g.questions) }} 分</span>
              <span class="pw-grow" /><button v-if="g.questions.length" @click="show('score', g.questions)">统一分值</button>
              <small v-else>拖入题目</small>
            </div>
            <article v-for="(q, i) in g.questions" :key="q.id" :data-item="q.id" class="app-choice-mark" :aria-current="selected === q.id"
              tabindex="0" draggable="true" @dragstart="$event.dataTransfer?.setData('application/x-paper-row', String(q.id))"
              @drop.stop.prevent="drop($event, q, g)" @click="select(q.id)" @dblclick="edit(q.id)" @contextmenu.prevent="edit(q.id)"
              @keydown.enter.self="edit(q.id)" @keydown.alt.up.prevent="move(q,g,i,-1)" @keydown.alt.down.prevent="move(q,g,i,1)">
              <div class="pw-row"><GripVertical :size="14" /><strong>{{ numbers.get(q.id) }}.</strong>
                <span class="pw-summary"><QuestionHtmlBlock :text="outlineText(q.question_text) || '配图题'" typeset-text inline /></span>
                <CheckCheck v-if="settings(q).checked_revision === q.revision" class="pw-ok" :size="15" />
                <button class="pw-score" @click.stop="edit(q.id)">{{ settings(q).score ?? '—' }} 分</button>
              </div>
              <div v-if="selected === q.id" class="pw-row pw-actions" @click.stop @dblclick.stop>
                <button title="上移" :disabled="!i" @click="move(q,g,i,-1)"><ArrowUp :size="14" /></button>
                <button title="下移" :disabled="i === g.questions.length - 1" @click="move(q,g,i,1)"><ArrowDown :size="14" /></button>
                <select :value="settings(q).lines" aria-label="作答留白" @change="lines(q, $event)">
                  <option v-for="n in lineCounts" :key="n" :value="n">{{ n ? '留 ' + n + ' 行' : '不留白' }}</option></select>
                <span class="pw-grow" /><button title="调整题目" @click="edit(q.id)"><Settings2 :size="15" /></button>
                <button title="从本卷移除" @click="changeDraft('移除', () => store.removeQuestion(q.id))"><Trash2 :size="14" /></button>
              </div>
            </article>
          </template>
        </div>
        <footer class="pw-row"><button v-if="undoLabel" class="pw-link" @click="undo">撤销{{ undoLabel }}</button>
          <span v-else>{{ active ? '第 ' + numbers.get(selected) + ' 题' : '拖动调序，双击调整题目' }}</span>
          <span class="pw-grow" />
          <button v-if="store.draft.layout_mode === 'sections'" class="pw-link" @click="show('sections')">管理分节</button>
          <button v-if="active" class="pw-link" @click="edit(selected)">调整题目</button></footer>
      </section>
      <div class="pw-grip" title="拖动调整大纲宽度，双击恢复" @pointerdown="resize($event)" @dblclick="outlineWidth = 336" />
      <PrintPreview ref="preview" :selected="selected" :numbers="numbers" :edition="edition"
        @select="select($event, true)" @edit="edit" @resize="resizeFigure" @header="show('header')" />
    </div>
    <PrintDialog v-if="panel" :mode="panel" :layout="layout" :questions="targets" :number="numbers.get(selected)"
      :figures="preview?.figuresFor(selected)" @close="panel = undefined" />
  </div>
</template>
