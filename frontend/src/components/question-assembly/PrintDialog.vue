<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { X } from '@lucide/vue'
import type { AssemblyQuestion, PaperPrintLayout, QuestionPrintSettings } from '../../api/assembly'
import { useAssemblyStore } from '../../stores/assembly'
import { useAssemblyEdits } from './assembly-edits'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { fontLabels, item, lineCounts, sizes, type PrintFigure } from './print-model'
import { canonicalTypeGroup, useSheetSections } from './assembly-sheet'

const props = defineProps<{
  mode: 'header' | 'fonts' | 'item' | 'score' | 'sections'
  number?: number
  figures?: PrintFigure[]
  questions: AssemblyQuestion[]
  layout: PaperPrintLayout
}>()
const emit = defineEmits<{ close: [] }>()
const store = useAssemblyStore()
const { edit } = useAssemblyEdits()
const dialog = ref<HTMLDialogElement>()
const title = ref(store.draft.title)
const subtitle = ref(store.draft.header_text)
const model = ref<PaperPrintLayout>({ ...props.layout, fonts: [...props.layout.fonts] })
const q = props.questions[0]
const initial = q ? item(props.layout, q) : null
const settings = ref<QuestionPrintSettings | null>(initial)
const checked = ref(!!q && initial?.checked_revision === q.revision)
const presets = ['小', '标准', '大', '特大']
const labels = { header: '卷头设置', fonts: '字号设置', item: '调整题目', score: '统一分值', sections: '管理分节' }
const { editableSections } = useSheetSections()
const sections = ref(editableSections.value.map(section => ({ ...section })))
function addSection() {
  sections.value.push({ id: 'section-' + crypto.randomUUID(), title: '分节 ' + (sections.value.length + 1), question_ids: [] })
}
if (props.mode === 'sections' && !sections.value.length) addSection()
const positions = { auto: '自动 · 大图放下方', beside: '题干右侧', left: '下方靠左', center: '下方居中', right: '下方靠右' }
const optionLayouts = { 0: '自动适配', 4: '一行四列', 2: '两行两列', 1: '四行一列' }
const hasOptions = props.figures?.some(f => f.kind === 'options')
  ?? (q && canonicalTypeGroup(q.question_type) === '选择题' && q.asset_urls.length >= 4)
const hasPicture = props.figures?.some(f => f.kind === 'figure') ?? true
const originalColumns = initial?.option_columns
const originalPosition = initial?.position
function resetPictures() {
  if (settings.value) Object.assign(settings.value, { position: 'auto', scale: 100, option_scale: 100, option_columns: 0 })
}

onMounted(() => dialog.value?.showModal())
function baseSize(value: number) {
  if (!Number.isFinite(value)) return
  model.value.base = Math.min(24, Math.max(11, Math.round(value * 2) / 2))
  model.value.fonts = sizes(model.value.base)
}
function apply() {
  if (props.mode === 'sections') {
    const next = sections.value.map(section => ({ ...section, title: section.title.trim() }))
    void edit('修改分节', () => store.replaceSections(next))
    dialog.value?.close()
    return
  }
  const layout = { ...props.layout }
  if (props.mode === 'header') {
    const { duration, fields, notes, knowledge, answer_sheet } = model.value
    Object.assign(layout, { duration: duration || null, fields, notes, knowledge, answer_sheet })
  } else if (props.mode === 'fonts') {
    layout.base = model.value.base
    layout.fonts = model.value.fonts
  } else if (settings.value) {
    const items = { ...layout.items }
    for (const target of props.questions) {
      const before = props.layout.items[target.id]
      const next = props.mode === 'score' ? item(layout, target) :
        { ...settings.value, checked_revision: checked.value ? target.revision : '' }
      const score = settings.value.score
      next.score = typeof score === 'number' ? score : null
      if (props.mode === 'score' && before?.lines == null) next.lines = null
      items[target.id] = next
    }
    layout.items = items
  }
  void edit(labels[props.mode], () => store.updateSettings({ print_layout: layout,
    ...(props.mode === 'header' ? { title: title.value.trim(), header_text: subtitle.value.trim() } : {}) }))
  dialog.value?.close()
}
</script>
<template>
  <dialog ref="dialog" class="pw-dialog" @close="emit('close')" aria-labelledby="pw-dialog-title">
    <form @submit.prevent="apply">
      <header class="pw-row"><strong id="pw-dialog-title">{{ mode === 'item' ? '第 ' + number + ' 题' : labels[mode] }}</strong>
        <span class="pw-grow" /><button type="button" title="关闭" @click="dialog?.close()"><X :size="17" /></button></header>
      <div class="pw-form">
        <template v-if="mode === 'sections'">
          <small>将题目拖到大纲里的分节标题即可归入该节。删除分节会保留题目。</small>
          <div v-for="(section, index) in sections" :key="section.id" class="pw-row">
            <input v-model="section.title" class="pw-grow" :aria-label="`第 ${index + 1} 节名称`" required pattern=".*\S.*" maxlength="80" />
            <span>{{ section.question_ids.length }} 题</span>
            <button type="button" :aria-label="`删除第 ${index + 1} 节`" @click="sections.splice(index, 1)"><X :size="15" /></button>
          </div>
          <button type="button" class="pw-link" :disabled="sections.length >= 99" @click="addSection">添加分节</button>
        </template>
        <template v-if="mode === 'header'">
          <label>主标题<input v-model="title" maxlength="120" placeholder="数学试卷" /></label>
          <label>副标题<input v-model="subtitle" maxlength="200" placeholder="例如，第一学期阶段练习" /></label>
          <label>考试时长（分钟）<input v-model.number="model.duration" type="number" min="1" max="600" placeholder="留空不显示" /></label>
          <label>考生信息<input v-model="model.fields" maxlength="80" placeholder="用空格分隔，留空隐藏" /></label>
          <small>各项之间用空格隔开，自动加横线。开启密封线后使用侧边信息栏。</small>
          <label>注意事项<textarea v-model="model.notes" maxlength="400" rows="3" placeholder="可分行填写" /></label>
          <label class="pw-check"><input v-model="model.knowledge" type="checkbox" />教师版显示知识点</label>
          <label class="pw-check"><input v-model="model.answer_sheet" type="checkbox" />为本卷启用答题卡</label>
        </template>
        <template v-if="mode === 'fonts'">
          <div class="pw-segments">
            <button v-for="(v, i) in [13, 15, 17, 19]" :key="v" type="button" :class="{active: model.base === v}" @click="baseSize(v)">
              {{ presets[i] }} {{ v }}
            </button>
          </div>
          <label>整体字号 · {{ model.base }} px
            <input type="range" :value="model.base" min="11" max="24" step="0.5" @input="baseSize(($event.target as HTMLInputElement).valueAsNumber)" />
          </label>
          <div class="pw-two">
            <label v-for="(label, i) in fontLabels" :key="label">{{ label }}
              <input v-model.number="model.fonts[i]" type="number" min="9" max="40" step="0.5" required />
            </label>
          </div>
          <button type="button" @click="baseSize(15)">恢复标准字号</button>
        </template>
        <template v-if="settings && q && (mode === 'score' || mode === 'item')">
          <div v-if="mode === 'item'" class="pw-rich">
            <QuestionContentRenderer :blocks="q.rich_content?.question_blocks" :fallback="q.question_text"
              empty-label="暂无题干" image-alt="题干配图" typeset-text />
            <details open><summary>答案与解析</summary><QuestionContentRenderer :blocks="q.rich_content?.answer_blocks"
              :fallback="q.answer_text" empty-label="暂无答案" image-alt="答案配图" typeset-text /></details>
          </div>
          <div v-else>将同时更改本组 {{ questions.length }} 道题的分值。</div>
          <div class="pw-two">
            <label>{{ mode === 'score' ? '每题分值' : '分值' }}
              <input v-model.number="settings.score" type="number" min="0" max="100" step="0.1" placeholder="使用原题分值" :required="mode === 'score'" /></label>
            <label v-if="mode === 'item'">作答留白<select v-model="settings.lines">
              <option v-for="n in lineCounts" :key="n" :value="n">{{ n ? n + ' 行' : '不留白' }}</option>
            </select></label>
          </div>
          <template v-if="mode === 'item'">
            <div v-if="hasPicture" class="pw-two">
              <label>独立配图位置<select v-model="settings.position"><option v-for="(name, key) in positions" :key="key" :value="key">{{ name }}</option></select></label>
              <label>配图大小 · {{ settings.scale }}%<input v-model.number="settings.scale" type="range" min="40"
                :max="settings.position === originalPosition ? figures?.find(f => f.kind === 'figure')?.max_scale ?? 160 : 160" /></label>
            </div>
            <div v-if="hasOptions" class="pw-two">
              <label>选项图排列<select v-model="settings.option_columns">
                <option v-for="(name, key) in optionLayouts" :key="key" :value="Number(key)">{{ name }}</option>
              </select></label>
              <label>选项图大小 · {{ settings.option_scale }}%<input v-model.number="settings.option_scale" type="range" min="40"
                :max="settings.option_columns === originalColumns ? figures?.find(f => f.kind === 'options')?.max_scale ?? 160 : 160" /></label>
            </div>
            <div v-if="hasOptions || hasPicture" class="pw-row">
              <small class="pw-grow">{{ hasOptions ? '拖动任一选项图的角点，四图同步缩放。自动模式会按图宽换行。' : '可在预览中拖动图片角点，拼图会整体等比缩放。' }}</small>
              <button v-if="settings.scale !== 100 || settings.position !== 'auto' || settings.option_columns || settings.option_scale !== 100"
                type="button" class="pw-link" @click="resetPictures">恢复自动</button>
            </div>
            <label class="pw-check"><input v-model="checked" type="checkbox" />已核对本题答案与解析</label>
          </template>
        </template>
      </div>
      <footer class="pw-row"><span class="pw-grow" /><button type="button" @click="dialog?.close()">取消</button>
        <button class="pw-primary" type="submit">应用到试卷</button></footer>
    </form>
  </dialog>
</template>
