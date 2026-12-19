<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { CheckCircle2, LoaderCircle } from '@lucide/vue'
import { ApiError } from '../../api/errors'
import { applyExtraction, previewExtraction, type ExtractionPlan } from '../../api/paper-proof'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import QuestionHtmlBlock from './QuestionHtmlBlock.vue'

const props = defineProps<{ paperId: number }>()
const emit = defineEmits<{ close: []; saved: [] }>()
const { confirm } = useConfirm()
const plan = shallowRef<ExtractionPlan>()
const position = ref(0)
const selected = ref<number[]>([])
const problem = ref('')
const saving = ref(false)
const updated = ref(0)
const items = computed(() => plan.value?.items ?? [])
const current = computed(() => items.value[position.value])
const matches = computed(() => items.value.filter(q => q.state === 'match'))
const review = computed(() => items.value.filter(q => q.state === 'review'))
const contentChanges = computed(() => items.value.filter(q => selected.value.includes(q.id) && !q.layout_only))
const labels = { match: '仅排版', review: '需核对', same: '一致', skip: '跳过' }
const sides = ['before', 'after'] as const

async function preview() {
  problem.value = ''
  plan.value = undefined
  selected.value = []
  try {
    const data = await previewExtraction(props.paperId)
    plan.value = data
    selected.value = matches.value.map(q => q.id)
    const first = review.value[0] ?? matches.value[0]
    position.value = first ? data.items.indexOf(first) : 0
  } catch (error) {
    problem.value = error instanceof ApiError && error.status === 404
      ? '找不到归档的 Word 或 PDF 原卷。题库未改动。' : '未能提取原卷，请检查原文件是否可读。题库未改动。'
  }
}
function toggleMatches() {
  const rest = selected.value.filter(id => !matches.value.some(q => q.id === id))
  selected.value = matches.value.every(q => selected.value.includes(q.id))
    ? rest : [...rest, ...matches.value.map(q => q.id)]
}
async function save() {
  if (!plan.value || !selected.value.length || saving.value) return
  const ids = [...selected.value]
  const changes = contentChanges.value.map(q => q.number)
  const impact = changes.length
    ? `第 ${changes.join('、')} 题将覆盖当前题面，原有分析和难度可能需要重新生成。`
    : '所选题目只更新排版，保留原有分析和难度。'
  if (!await confirm({
    title: `确认更新 ${ids.length} 道题的题面？`,
    message: impact + '原文件、答案解析、知识点标签、考试关联和历史成绩均保留。',
    confirmLabel: '确认更新',
  })) return
  saving.value = true
  try {
    updated.value = await applyExtraction(props.paperId, plan.value.revision, ids)
    emit('saved')
  } catch (error) {
    const conflict = error instanceof ApiError && error.status === 409
    problem.value = conflict ? '试卷或原文件已变化，本次未更新。请重新预览。' : '未能确认更新结果，请重新预览核实。'
    if (!conflict) emit('saved')
  } finally {
    saving.value = false
  }
}
onMounted(preview)
onBeforeRouteLeave(() => !saving.value)
</script>

<template>
  <AppDialog open title="重新提取原卷" layout="fullscreen" :close-on-outside="false" :dismissible="!saving"
    @update:open="open => { if (!open && !saving) emit('close') }">
    <template #header-extra><span class="paper-name">{{ plan?.title }}</span></template>
    <div v-if="updated" class="message" role="status">
      <CheckCircle2 :size="36" class="success" />
      <strong>已更新 {{ updated }} 道题的题面</strong>
      <span>题目 ID、答案与解析、知识点标签、考试关联和历史成绩均已保留。</span>
    </div>
    <div v-else-if="problem" class="message" role="alert">
      {{ problem }} <AppButton @click="preview">重新预览</AppButton>
    </div>
    <div v-else-if="!plan" class="message" role="status">
      <LoaderCircle class="animate-spin" :size="28" />
      正在本机读取原卷并比对题面，暂不写入题库…
    </div>
    <template v-else>
      <div class="summary">
        <strong>共 {{ items.length }} 题</strong>
        <span>仅排版 {{ matches.length }}</span>
        <span class="review">需核对 {{ review.length }}</span>
        <span>一致 {{ items.filter(q => q.state === 'same').length }}</span>
        <span>跳过 {{ items.filter(q => q.state === 'skip').length }}</span>
        <span v-if="plan.extra.length" class="review">原卷另有第 {{ plan.extra.join('、') }} 题，未新增</span>
      </div>
      <div v-if="current" class="workspace">
        <aside>
          <header>
            <strong>选择更新的题</strong>
            <AppButton v-if="matches.length" size="small" variant="ghost" :disabled="saving" @click="toggleMatches">
              {{ matches.every(q => selected.includes(q.id)) ? '取消全选排版' : '全选仅排版' }}
            </AppButton>
          </header>
          <nav aria-label="题面变化">
            <div v-for="(item, index) in items" :key="index" :class="{ active: position === index }">
              <input v-model="selected" type="checkbox" :value="item.id" :aria-label="`更新第 ${item.number} 题`"
                :disabled="saving || item.state === 'skip' || item.state === 'same'" @change="position = index" />
              <button type="button" :aria-current="position === index" @click="position = index">
                第 {{ item.number }} 题 <span :class="item.state">{{ labels[item.state] }}</span>
              </button>
            </div>
          </nav>
        </aside>
        <section :key="position" class="comparison">
          <header>
            <strong>第 {{ current.number }} 题</strong>
            <span :class="current.state">{{ current.reason }}</span>
            <span v-if="current.state === 'review' && current.layout_only">仅排版，保留原分析</span>
          </header>
          <div class="pair">
            <article v-for="side in sides" :key="side">
              <h3>
                {{ side === 'before' ? '当前题面' : '重新提取结果' }}
                <small v-if="current[side]">{{ current[side].formulas }} 个 Word 公式 · {{ current[side].pictures.length }} 张图</small>
              </h3>
              <template v-if="current[side]">
                <template v-if="current[side].blocks.length">
                  <QuestionHtmlBlock v-for="(block, i) in current[side].blocks" :key="i" :html="block.html" :text="block.text" typeset-text wrap />
                </template>
                <QuestionHtmlBlock v-else :text="current[side].text" typeset-text wrap />
                <div v-for="(picture, i) in current[side].pictures" :key="i" class="figure">
                  <img v-if="picture" :src="'data:image/png;base64,' + picture" :alt="`配图 ${i + 1}`" />
                  <span v-else>配图 {{ i + 1 }} 暂无法预览</span>
                </div>
              </template>
              <span v-else>未找到唯一对应的题面</span>
            </article>
          </div>
        </section>
      </div>
      <p v-else class="message">题库中没有可比对的题目。</p>
    </template>
    <template #footer>
      <div v-if="plan && !updated && !problem" class="notice">
        <strong>已选 {{ selected.length }} 题</strong>
        <span v-if="contentChanges.length" class="review">含 {{ contentChanges.length }} 题内容变动，可能影响原分析和难度。</span>
        <span v-else>只更新题面。答案、标签、考试关联与成绩均保留。</span>
      </div>
      <AppButton :disabled="saving" @click="emit('close')">返回试卷库</AppButton>
      <AppButton v-if="plan && !updated && !problem" variant="primary" :loading="saving" loading-label="正在校验并保存"
        :disabled="!selected.length || saving" @click="save">更新所选题面（{{ selected.length }}）</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.paper-name, .summary, .notice, .workspace { font-size: var(--font-size-dense); color: var(--color-text-secondary); }
.paper-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 60vw; }
.message { margin: auto; display: grid; justify-items: center; gap: 16px; color: var(--color-text-secondary); }
.message strong { font-size: var(--font-size-h2); }
.summary, .notice, header, h3 { display: flex; gap: 16px; align-items: center; }
.summary { padding: 10px 24px 18px; flex-wrap: wrap; }
.notice { margin-right: auto; }
.workspace { display: grid; grid-template-columns: 240px minmax(0, 1fr); gap: 16px; min-height: 0; flex: 1; padding: 0 24px 18px; }
aside, .comparison { overflow: hidden; display: flex; flex-direction: column; border: 1px solid var(--color-border); border-radius: 12px; }
header { min-height: 52px; padding: 0 16px; border-bottom: 1px solid var(--color-border); }
aside header, h3, nav button { justify-content: space-between; }
strong, h3 { color: var(--color-text); }
nav, .pair { overflow-y: auto; scrollbar-gutter: stable; }
nav { padding: 8px; }
nav div, nav button { display: flex; align-items: center; gap: 12px; }
nav div { padding: 0 12px; border-radius: 8px; }
nav button { flex: 1; min-height: 44px; cursor: pointer; color: var(--color-text); }
nav input { width: 16px; height: 16px; accent-color: var(--color-accent); }
nav div:hover { background: var(--color-bg-app); }
nav .active { background: color-mix(in srgb, var(--color-accent) 10%, transparent); }
.match, .success { color: var(--color-success, #147759); }
.review { color: var(--color-warning, #965307); }
.same, .skip, small { color: var(--color-text-muted); font-weight: normal; }
.pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); flex: 1; }
article { padding: 18px 24px; overflow-wrap: anywhere; font-size: var(--font-size-body); line-height: 1.9; color: var(--color-text); }
article + article { border-left: 1px solid var(--color-border); }
h3 { margin: 0 0 20px; font-size: var(--font-size-body); }
.figure { margin-top: 16px; }
.figure img { max-width: 100%; max-height: 320px; }
</style>
