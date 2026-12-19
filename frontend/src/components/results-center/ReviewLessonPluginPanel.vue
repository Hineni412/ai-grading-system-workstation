<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import { lessonSource } from '../../api/question-generation'
import AppButton from '../design-system/AppButton.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { reviewLessonsApi, type LessonDraft, type LessonCard, type LessonItem, type Plugin,
  type Materials, type SampleView, type StagePage, type Teaching } from '../../api/review-lessons'

const props = defineProps<{ draft: LessonDraft; card: LessonCard; item: LessonItem }>()
const emit = defineEmits<{ update: [value: Teaching, page: StagePage] }>()
const config = computed(() => props.item.teaching)
const router = useRouter()
const generationTargets = computed(() => props.item.parts.flatMap(part => part.steps.flatMap((step,i) =>
  step.errors.filter(e => !e.predicted && (e.count ?? 0)>0 && e.title.trim()).map(error => ({
    error, step: step.id, label: [part.label, '第'+(i+1)+'步'].filter(Boolean).join(' · '),
  })))))
async function startGeneration(stepId?:string,errorId?:string) {
  try {
    const { card,target } = await lessonSource(props.draft, props.item.id, stepId, errorId)
    await router.push({ path: '/question-generation', query: { card, target:target || undefined } })
  } catch (error) {
    failure.value = error instanceof Error ? error.message : '讲评母题未载入'
  }
}
const studio = computed(() => props.item.studio)
const labels: Record<Plugin, string> = {
  diagnosis: '题目诊断与亮眼表扬', chart: '学情错解分布图', paper: '原卷实拍找茬',
  steps: '步骤采分与白板讲解', clue: '解题思路提示', reference: '深圳参考答案', variants: '变式巩固与倒计时',
}
const available = computed(() => (Object.keys(labels) as Plugin[]).filter(key => {
  if (key === 'diagnosis') return true
  if (key === 'variants') return !!props.card.variant_candidates?.length
  if (key === 'paper') return !!studio.value?.samples.length
  if (key === 'steps' && studio.value?.segment !== 'written') return false
  return studio.value?.[key]
}))
function change(value: Partial<Teaching>, page: StagePage = 'diagnosis') {
  emit('update', { ...config.value, ...value }, page)
}
function toggle(key: Plugin) {
  const plugins = { ...config.value.plugins, [key]: !config.value.plugins[key] }
  change({ plugins }, plugins[key] && (key === 'chart' || key === 'steps' || key === 'paper') ? key : 'diagnosis')
}
const cls = ref('')
const layer = ref('')
const limit = ref(4)
const classes = computed(() => [...new Set(studio.value?.samples.map(s => s.cls))])
const filtered = computed(() => (studio.value?.samples ?? []).filter(s =>
  (!cls.value || s.cls === cls.value) && (!layer.value || (layer.value === 'hope' ? s.hopeful : s.label !== '错卷'))))
const visible = computed(() => filtered.value.slice(0, limit.value))
const crops = ref<Record<string, SampleView>>({})
const materials = shallowRef<Materials>()
const failure = ref('')
const retry = ref(0)
watch([cls, layer], () => { limit.value = 4 })
watch(() => [props.item.id, props.draft.source_id], () => {
  cls.value = layer.value = ''
  limit.value = 4
  crops.value = {}
  materials.value = undefined
  failure.value = ''
})
watch(() => [props.item.id, props.draft.source_id, config.value.plugins.paper, visible.value, retry.value],
  (_, __, cleanup) => {
    if (!config.value.plugins.paper) return
    const controller = new AbortController()
    const { signal } = controller
    cleanup(() => controller.abort())
    for (const row of visible.value) {
      if (crops.value[row.id]) continue
      void reviewLessonsApi.sample(props.draft, props.item.id, row.id, signal).then(value => {
        if (!signal.aborted) crops.value[row.id] = value
      }).catch(() => { if (!signal.aborted) failure.value = '部分原卷未加载' })
    }
  }, { immediate: true })

watch(() => [props.item.id, props.draft.source_id, config.value.plugins.variants, retry.value], (_, __, cleanup) => {
  if (!props.card.variant_candidates?.length || !config.value.plugins.variants || materials.value) return
  const controller = new AbortController()
  cleanup(() => controller.abort())
  void reviewLessonsApi.materials(props.draft, props.item.id, controller.signal)
    .then(result => { if (!controller.signal.aborted) materials.value = result })
    .catch(() => { if (!controller.signal.aborted) failure.value = '变式题未加载' })
}, { immediate: true })

function selectSample(id: string) {
  const ids = config.value.sampleIds
  const sampleIds = ids.includes(id) ? ids.filter(k => k !== id) : [...ids, id]
  change({ sampleIds, displayMode: sampleIds.length === 2 ? 'compare' : 'single' }, 'paper')
}
function selectVariant(id: number) {
  const ids = config.value.variantIds
  change({ variantIds: ids.includes(id) ? ids.filter(k => k !== id) : [...ids, id] },
    config.value.plugins.steps && studio.value?.steps ? 'steps' : 'diagnosis')
}
function content(html: string) {
  return html.replace(/data-lesson-asset="([^"]+)"/g, (_, id: string) => 'src="' + (materials.value?.images[id] ?? '') + '"')
}

</script>

<template>
  <aside class="rl-panel rl-scroll" aria-label="教学插件">
    <h3>{{ item.id }} · 教学插件</h3>
    <template v-if="item.bank_id">
      <section v-if="generationTargets.length" class="lesson-variants">
        <strong>按错因出变式</strong>
        <div v-for="t in generationTargets" :key="t.step+'-'+t.error.id">
          <small>{{ t.label }} · {{ t.error.count }} 人</small>
          <div>{{ t.error.title }}</div>
          <AppButton size="small" variant="secondary" @click="startGeneration(t.step,t.error.id)">针对此错因出题</AppButton>
        </div>
      </section>
      <AppButton v-else size="small" @click="startGeneration()">出变式</AppButton>
    </template>
    <p v-if="!config.included">勾选左侧题号后纳入本课。</p>
    <label v-for="key in available" :key="key" class="rl-switch">
      {{ labels[key] }}
      <input type="checkbox" role="switch" :data-plugin="key" :checked="config.plugins[key]" @change="toggle(key)">
    </label>
    <p v-if="failure" role="alert">{{ failure }} <button @click="failure = ''; retry++">重试</button></p>
    <section v-if="available.includes('paper') && config.plugins.paper">
      <h4>学生原卷 · {{ config.sampleIds.length }}/2</h4>
      <div class="rl-options">
        <button :aria-pressed="config.displayMode === 'single'" @click="change({displayMode:'single'},'paper')">单卷找茬</button>
        <button :aria-pressed="config.displayMode === 'compare'" :disabled="config.sampleIds.length !== 2"
          @click="change({displayMode:'compare'},'paper')">双栏对比</button>
      </div>
      <div class="rl-options">
        <select v-model="cls" aria-label="按班筛选"><option value="">全部班</option><option v-for="c in classes" :key="c">{{ c }}</option></select>
        <select v-model="layer" aria-label="名单分层">
          <option value="">全部名单</option><option value="hope">⭐ 有希望做对</option><option value="good">满分 · 另解</option>
        </select>
      </div>
      <p v-if="!visible.length">当前筛选下没有样本。</p>
      <label v-for="s in visible" :key="s.id" class="rl-example">
        <input type="checkbox" :checked="config.sampleIds.includes(s.id)" :data-sample="s.id"
          :disabled="!config.sampleIds.includes(s.id) && (config.sampleIds.length >= 2 || !crops[s.id]?.src)" @change="selectSample(s.id)">
        {{ s.name }} · {{ s.score }}/{{ s.max }} 分
        <small>{{ s.tag || s.label }} {{ s.hopeful ? '⭐ 有希望做对' : '' }} {{ s.tag && s.label === '另解' ? '另解' : '' }}</small>
        <span v-if="crops[s.id]?.src" class="rl-crop">
          <img :src="crops[s.id]?.src ?? undefined" alt="身份区已遮挡的作答">
        </span>
        <small v-else>{{ crops[s.id] ? '暂无可安全展示的裁图' : '读取中…' }}</small>
        <small v-if="crops[s.id]?.workBox">作答区放大 {{ (1 / (crops[s.id]?.workBox?.[2] || 1)).toFixed(1) }} 倍</small>
      </label>
      <button v-if="visible.length < filtered.length" @click="limit += 4">查看更多原卷</button>
    </section>
    <section v-if="available.includes('variants') && config.plugins.variants">
      <h4>变式巩固 · 已选 {{ config.variantIds.length }} 道</h4>
      <div class="rl-options">
        <button v-for="seconds in [60,90,120]" :key="seconds" :aria-pressed="config.countdown === seconds"
          @click="change({countdown:seconds})">{{ seconds }} 秒</button>
      </div>
      <article v-for="v in materials?.variants" :key="v.id" class="rl-example">
        <label><input type="checkbox" :data-variant="v.id" :checked="config.variantIds.includes(v.id)" @change="selectVariant(v.id)">
          {{ v.match }} · 难度 {{ card.variant_candidates?.find(c => c.id === v.id)?.difficulty ?? '未标注' }}</label>
        <small>{{ item.type_display || card.type_display || card.type_key }}</small>
        <QuestionHtmlBlock :html="content(v.stem)" wrap />
        <details v-if="v.answer"><summary>预览答案</summary><QuestionHtmlBlock :html="content(v.answer)" wrap /></details>
      </article>
    </section>
  </aside>
</template>
<style scoped>
.lesson-variants {display:grid;gap:var(--space-2);margin-block:var(--space-3)}
.lesson-variants>div {border-top:1px solid var(--color-border-default);padding-top:var(--space-2);display:grid;gap:4px;justify-items:start}
.lesson-variants small {color:var(--color-text-secondary)}
</style>
