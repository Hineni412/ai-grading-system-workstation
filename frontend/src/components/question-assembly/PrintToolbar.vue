<script setup lang="ts">
import { computed, defineAsyncComponent, ref } from 'vue'
import { Check, ChevronDown, Download, Files, Trash2 } from '@lucide/vue'
import { useAssemblyStore } from '../../stores/assembly'
import type { PaperPrintLayout } from '../../api/assembly'
import { ApiError } from '../../api/errors'
import { bundles, defaults, editions, exportFormats, formats, paperBundles, papers, printApi,
  type Bundle, type Edition, type PrintFormat } from './print-model'

const props = defineProps<{ layout: PaperPrintLayout; edition: Edition; warnings: string[]; unchecked: number }>()
const emit = defineEmits<{
  setup: [mode: 'header' | 'fonts']; edition: [value: Edition]
}>()
const AssemblyHistory = defineAsyncComponent(() => import('./AssemblyHistory.vue'))
const historyOpen = ref(false)
const store = useAssemblyStore()
const menu = ref('')
const error = ref('')
const exporting = ref<PrintFormat>()
const switching = ref(false)
const copies = ref<Awaited<ReturnType<typeof printApi.copies>>>([])
const disabled = computed(() => !!exporting.value || switching.value || !store.canExport ||
  !!store.missingQuestionIds.length || store.questionsState !== 'ready')
function paper(event: Event) {
  const paper = (event.target as HTMLSelectElement).value as PaperPrintLayout['paper']
  void store.updateSettings({ print_layout: { ...props.layout, paper, seal: paper === 'A3' } })
}
async function download(version: Bundle, format: PrintFormat) {
  menu.value = ''
  if (disabled.value) return
  const warnings = [...props.warnings]
  if (props.unchecked && ['teacher', 'pair', 'all'].includes(version)) warnings.push(props.unchecked + ' 题待核对')
  if (warnings.length && !window.confirm(warnings.join('，') + '。仍要导出' + bundles[version] + '吗？')) return
  error.value = ''
  exporting.value = format
  try {
    await printApi.download(store.draft.revision, version, store.draft.title, format)
  } catch (err) {
    error.value = err instanceof ApiError && err.code.startsWith('assembly_') ? err.message : '导出失败，请检查排版后重试。'
  } finally {
    exporting.value = undefined
  }
}
async function toggle(next: string) {
  menu.value = menu.value === next ? '' : next
  if (menu.value === 'files') {
    try {
      copies.value = await printApi.copies()
    } catch { error.value = '无法读取试卷副本。' }
  }
}
async function change(action: 'new' | 'duplicate' | 'save' | 'open' | 'remove', id = '') {
  if (switching.value || !await store.whenSaved()) return
  error.value = ''
  switching.value = true
  const original = store.draft
  try {
    if (action === 'remove') {
      if (window.confirm('删除这份副本？当前试卷和历史出卷记录会保留。')) copies.value = await printApi.remove(id)
      return
    }
    if (original.order_ids.length || original.title || original.print_layout) {
      copies.value = await printApi.archive(original.revision)
    }
    if (action === 'save') return
    const next = action === 'open' ? await printApi.open(id) : action === 'duplicate'
      ? { ...original, title: (original.title || '数学试卷').slice(0, 115) + ' 副本' }
      : { revision: original.revision, title: '', header_text: '', include_answer: true,
          preview_mode: 'student' as const, layout_mode: 'grouped_by_type' as const,
          order_ids: [], basket_ids: [], sections: [], print_layout: defaults() }
    if (store.draft.revision !== original.revision || store.saveState !== 'idle') {
      error.value = '试卷刚刚有改动，请重新选择。'
      return
    }
    if (await store.save(next)) emit('edition', 'student')
    menu.value = ''
  } catch { error.value = '试卷操作未完成，请刷新后重试。' }
  finally { switching.value = false }
}
</script>
<template>
  <div class="pw-bar" @keydown.esc="menu = ''">
    <div class="pw-anchor">
      <button class="pw-title" @click="toggle('files')"><Files :size="16" />
        <strong>{{ store.draft.title || '数学试卷' }}</strong><ChevronDown :size="13" /></button>
      <div v-if="menu === 'files'" class="pw-menu pw-files">
        <div class="pw-row"><button :disabled="switching" @click="change('new')">新建试卷</button>
          <button :disabled="switching" @click="change('duplicate')">复制试卷</button>
          <button :disabled="switching" @click="change('save')">保存副本</button></div>
        <button @click="menu = ''; historyOpen = true">历史导出记录</button>
        <small>切换前会自动保留当前试卷的副本。</small>
        <div v-for="c in copies" :key="c.id" class="pw-row">
          <button :disabled="switching" @click="change('open', c.id)">{{ c.title }} · {{ c.count }} 题 · 版本 {{ c.revision }}</button>
          <button title="删除副本" :disabled="switching" @click="change('remove', c.id)"><Trash2 :size="14" /></button>
        </div>
      </div>
    </div>
    <span class="pw-status" aria-live="polite"><Check v-if="store.saveState === 'idle'" :size="13" />
      {{ store.saveState === 'idle' ? '已保存' : store.saveState === 'saving' ? '保存中' : '未保存' }}</span>
    <span class="pw-grow" />
    <button @click="emit('setup', 'header')">卷头</button>
    <select :value="layout.paper" aria-label="纸张规格" @change="paper">
      <option v-for="(label, code) in formats" :key="code" :value="code">{{ label }}</option>
    </select>
    <label class="pw-check" title="仅印在学生卷上"><input type="checkbox" :checked="layout.seal"
      @change="store.updateSettings({ print_layout: { ...layout, seal: !layout.seal } })" />密封线</label>
    <button @click="emit('setup', 'fonts')">字号 {{ layout.base }}</button>
    <span class="pw-grow" />
    <div class="pw-segments">
      <button v-for="(name, key) in (layout.answer_sheet ? editions : papers)" :key="key" :class="{active: edition === key}"
        :aria-pressed="edition === key" @click="emit('edition', key)">{{ name }}</button>
    </div>
    <div v-for="(name, format) in exportFormats" :key="format" class="pw-anchor pw-export"
      :class="{ 'pw-export-default': format === 'docx' }">
      <button :disabled="disabled" @click="download(edition, format)"
        :title="format === 'docx' ? '下载可编辑的 Word 文档，分页可能与预览略有差异' : '与预览版面一致，适合直接打印'">
        <Download v-if="format === 'docx'" :size="15" />{{ exporting === format ? '导出中…' : '导出 ' + name }}</button>
      <button :title="'更多 ' + name + ' 导出选项'" :aria-label="'更多 ' + name + ' 导出选项'"
        :aria-expanded="menu === format" @click="toggle(format)"><ChevronDown :size="14" /></button>
      <div v-if="menu === format" class="pw-menu">
        <small>{{ name }} · {{ format === 'docx' ? '可编辑，分页可能与预览略有差异' : '与预览版面一致' }}</small>
        <button v-for="(label, key) in (layout.answer_sheet ? bundles : paperBundles)" :key="key"
          :disabled="disabled" @click="download(key, format)">{{ label }}
          <small>{{ key in editions ? name : 'ZIP' }}</small></button>
      </div>
    </div>
    <button v-if="menu" class="pw-dismiss" aria-label="关闭菜单" @click="menu = ''" />
  </div>
  <AssemblyHistory v-if="historyOpen" @close="historyOpen = false" @restored="emit('edition', 'student')" />
  <div v-if="error || (store.message && store.saveState !== 'idle')" class="pw-warning" role="alert">
    {{ error || store.message }}
    <button v-if="error" @click="error = ''">关闭</button>
    <button v-else-if="store.saveState !== 'idle'" @click="store.load()">重新加载</button>
  </div>
</template>
