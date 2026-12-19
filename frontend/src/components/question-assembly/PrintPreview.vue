<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { FileText, Maximize2, Minus, Plus, RefreshCw } from '@lucide/vue'
import { useAssemblyStore } from '../../stores/assembly'
import { ApiError } from '../../api/errors'
import { editions, printApi, type Edition, type PrintPage, type PrintFigure } from './print-model'
import PrintFigureHandles from './PrintFigureHandles.vue'

const props = defineProps<{ edition: Edition; selected: number; numbers: Map<number, number> }>()
const emit = defineEmits<{ select: [id: number]; edit: [id: number]; header: []; resize: [figure: PrintFigure, scale: number] }>()
const store = useAssemblyStore()
const pages = ref<PrintPage[]>([])
const total = ref(0)
const error = ref('')
const busy = ref(false)
const zoom = ref(0)
const surface = ref<HTMLElement>()
const stale = computed(() => store.saveState !== 'idle' || busy.value || !!error.value)
let controller: AbortController | undefined
let timer: ReturnType<typeof setTimeout> | undefined

function cancel() {
  clearTimeout(timer)
  controller?.abort()
  busy.value = false
}
onBeforeUnmount(cancel)

async function render(offset = 0) {
  cancel()
  controller = new AbortController()
  const { signal } = controller
  busy.value = true
  error.value = ''
  try {
    const data = await printApi.preview(store.draft.revision, props.edition, offset, signal)
    if (signal.aborted) return
    pages.value = offset ? [...pages.value, ...data.pages] : data.pages
    total.value = data.total
    busy.value = false
    if (!offset && props.selected) await locate(props.selected)
  } catch (err) {
    if (signal.aborted) return
    if (!offset) {
      pages.value = []
      total.value = 0
    }
    error.value = err instanceof ApiError && err.code.startsWith('assembly_') ? err.message : '暂时无法生成预览，请稍后重试。'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
watch([() => store.draft.revision, () => props.edition, () => store.saveState, () => store.selectedQuestionCount],
  ([, edition, state, count], old) => {
    cancel()
    error.value = ''
    if (!count || edition !== old?.[1]) {
      pages.value = []
      total.value = 0
    }
    if (!count || state !== 'idle') return
    busy.value = true
    timer = setTimeout(() => void render(), 400)
  }, { immediate: true })

async function locate(id: number) {
  await nextTick()
  const target = surface.value?.querySelector<HTMLElement>('[data-region="' + id + '"]')
  if (target) target.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  else if (!stale.value && pages.value.length < total.value && props.selected === id) {
    const offset = pages.value.length
    await render(offset)
    if (pages.value.length > offset && props.selected === id) await locate(id)
  }
}
function figuresFor(id: number) {
  if (!pages.value.some(p => p.regions.some(r => r.id === id)) || props.edition === 'sheet') return
  return pages.value.flatMap(p => p.figures ?? []).filter(f => f.id === id)
}
defineExpose({ locate, figuresFor })
function scale(delta: number) {
  const actual = surface.value?.querySelector<HTMLElement>('.pw-page')?.offsetWidth
  const fit = actual && pages.value[0] ? Math.round(actual * 75 / pages.value[0].width) : 100
  zoom.value = Math.max(50, Math.min(200, (zoom.value || fit) + delta))
}
</script>
<template>
  <section class="pw-preview" aria-label="试卷预览">
    <header class="pw-row">
      <strong>{{ editions[edition] }}</strong>
      <span v-if="busy" class="pw-faint" role="status">正在排版…</span>
      <span v-else-if="total" class="pw-faint">共 {{ total }} 张</span>
      <span class="pw-grow" />
      <span v-if="pages.some(page => page.figures?.length)" class="pw-faint">拖动图片角点调大小</span>
      <button title="缩小" @click="scale(-10)"><Minus :size="15" /></button>
      <button title="适合宽度" @click="zoom = 0"><Maximize2 :size="14" />{{ zoom ? zoom + '%' : '适宽' }}</button>
      <button title="放大" @click="scale(10)"><Plus :size="15" /></button>
    </header>
    <div v-if="error" class="pw-warning" role="alert">{{ error }}
      <button @click="render()"><RefreshCw :size="14" />重试</button>
    </div>
    <div ref="surface" class="pw-surface">
      <div v-if="!store.selectedQuestionCount" class="pw-empty">
        <FileText :size="36" :stroke-width="1.4" />
        <strong>组卷篮里还没有题目</strong>
        <span>在题库、课堂讲评或 AI 生题中加入题目，再回这里排版和导出。</span>
        <div class="pw-row">
          <RouterLink class="pw-pick" to="/question-bank?tab=tag">去题库选题</RouterLink>
          <button @click="emit('header')">先设置卷头</button>
        </div>
      </div>
      <div v-else-if="!pages.length && busy" class="pw-empty">
        <span>正在生成试卷预览，首次排版需要几秒钟…</span>
      </div>
      <div v-for="(page, i) in pages" :key="i" class="pw-page" :class="{ stale }"
        :style="{ width: zoom ? page.width * zoom / 75 + 'px' : '100%' }">
        <img :src="page.image" :alt="editions[edition] + '第' + (i + 1) + '张'" draggable="false" />
        <button v-for="(r, j) in page.regions" :key="j" :data-region="r.id" :disabled="stale"
          :class="{ chosen: selected === r.id && r.id > 0 }"
          :title="r.id ? '第 ' + numbers.get(r.id) + ' 题 · 双击调整' : '编辑卷头'"
          :style="{ left: r.x + '%', top: r.y + '%', width: r.width + '%', height: r.height + '%' }"
          @click="r.id ? emit('select', r.id) : emit('header')" @dblclick="r.id && emit('edit', r.id)"
          @keydown.enter.prevent="r.id ? emit('edit', r.id) : emit('header')" />
        <PrintFigureHandles v-for="(f, k) in page.figures" :key="'image-' + k"
          :figure="f" :number="numbers.get(f.id)" :selected="selected === f.id" :disabled="stale"
          @select="emit('select', f.id)" @edit="emit('edit', f.id)" @resize="emit('resize', f, $event)" />
      </div>
      <button v-if="pages.length < total" class="pw-more" :disabled="stale" @click="render(pages.length)">继续查看后面的纸张</button>
    </div>
  </section>
</template>
