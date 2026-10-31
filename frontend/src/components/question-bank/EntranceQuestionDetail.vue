<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { questionBankApi } from '../../api/question-bank'
import type {
  EntranceCell, EntranceCorrespondenceItem, EntranceSameTypeItem,
  EntranceTypeOccurrence, EntranceTypeRow, QuestionBankDetail,
} from '../../api/question-bank'
import { useAssemblyStore } from '../../stores/assembly'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{
  row: EntranceTypeRow | null
  occurrence: EntranceTypeOccurrence | null
  cell: EntranceCell | null
  volumes: { id: string; order: number; label: string; grade: string; semester: string }[]
  selectedOrder: number | null
  newestYear: number | null
  yearCount: number
}>()
const emit = defineEmits<{ select: [occurrence: EntranceTypeOccurrence] }>()
const assembly = useAssemblyStore()
const TAG_TEXT: Record<string, string> = {
  fixed_position: '题位固定', high_points: '高分值', difficulty_up: '难度上升',
}
const occ = computed(() => props.occurrence)
watch(() => props.occurrence?.question_id, () => {
  shownQuestionId.value = null
  answerOpen.value = false
})
const shownQuestionId = ref<number | null>(null)
const shownTitle = ref('')
const shownQid = computed(() => shownQuestionId.value ?? occ.value?.question_id ?? null)
const detail = ref<QuestionBankDetail | null>(null)
const detailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const answerOpen = ref(false)
const sameItems = ref<EntranceSameTypeItem[]>([])
const sameState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const sameTab = ref<'ordinary' | 'entrance'>('ordinary')
const corrTier = ref<'A' | 'B' | null>(null)
const corrItems = ref<EntranceCorrespondenceItem[]>([])
const corrState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
let token = 0
const inBasket = computed(() => shownQid.value != null && assembly.draft.basket_ids.includes(shownQid.value))
const backToReference = computed(() => shownQuestionId.value != null)
const sameCounts = computed(() => props.row?.same_type_counts ?? null)
const sameOrdinary = computed(() => sameItems.value.filter(item => item.kind === 'ordinary'))
const sameEntrance = computed(() => sameItems.value.filter(item => item.kind === 'entrance'))

async function loadDetail() {
  const id = shownQid.value
  if (id == null) { detail.value = null; detailState.value = 'idle'; return }
  const my = ++token
  detailState.value = 'loading'
  try {
    const value = await questionBankApi.getQuestion(id)
    if (my === token) { detail.value = value; detailState.value = 'ready' }
  } catch { if (my === token) detailState.value = 'error' }
}
let sameToken = 0
async function loadSame() {
  const id = props.occurrence?.question_id
  if (id == null || props.row?.kind !== 'type') { sameItems.value = []; sameState.value = 'idle'; return }
  const my = ++sameToken
  sameState.value = 'loading'
  try {
    const result = await questionBankApi.entranceSameType(id)
    if (my !== sameToken) return
    sameItems.value = result.items
    sameState.value = 'ready'
    if (sameTab.value === 'ordinary' && !sameOrdinary.value.length && sameEntrance.value.length) sameTab.value = 'entrance'
    if (sameTab.value === 'entrance' && !sameEntrance.value.length && sameOrdinary.value.length) sameTab.value = 'ordinary'
  } catch { if (my === sameToken) sameState.value = 'error' }
}
watch(shownQid, () => { answerOpen.value = false; void loadDetail() }, { immediate: true })
watch(() => props.occurrence?.question_id, () => { corrTier.value = null; corrItems.value = []; void loadSame() }, { immediate: true })

function relationText(item: EntranceSameTypeItem): string {
  if (item.relation === '待核对' || item.difficulty_gap == null) return '难度待核对'
  if (item.relation === '相当') return '难度相当'
  return `${item.relation} ${item.difficulty_gap > 0 ? '+' : '−'}${Math.abs(item.difficulty_gap).toFixed(1)}`
}
function relationClass(item: EntranceSameTypeItem): string {
  return item.relation === '相当' ? 'is-eq' : item.relation === '偏难' ? 'is-up' : item.relation === '偏易' ? 'is-down' : ''
}
function tagLabel(tag: string): string {
  if (tag === 'all_years') return `${props.yearCount} 年都出现`
  if (tag === 'new_in_newest') return `${props.newestYear} 新出现`
  if (tag === 'absent_in_newest') return `${props.newestYear} 未出现`
  return TAG_TEXT[tag] ?? tag
}
const volumeLabel = computed(() => {
  const map = new Map(props.volumes.map(v => [v.id, `${v.grade.replace('年级', '')}${v.semester.startsWith('上') ? '上' : v.semester.startsWith('下') ? '下' : ''}`]))
  return (id: string) => map.get(id) ?? id
})
const volumeOrder = computed(() => new Map(props.volumes.map(v => [v.id, v.order])))
function sectionClass(volumeId: string): string {
  const order = volumeOrder.value.get(volumeId)
  return props.selectedOrder != null && order != null && order <= props.selectedOrder ? 'is-learned' : 'is-unlearned'
}
function choose(occurrence: EntranceTypeOccurrence) { emit('select', occurrence) }
async function toggleBasket() {
  if (shownQid.value == null) return
  if (assembly.loadState === 'idle') await assembly.load()
  if (inBasket.value) await assembly.removeQuestion(shownQid.value)
  else await assembly.addQuestions([shownQid.value])
}
function showSame(item: EntranceSameTypeItem) {
  shownQuestionId.value = item.question_id
  shownTitle.value = `同型题 · ${item.paper_title} 第 ${item.question_number} 题 · ${relationText(item)}`
}
function showCorrespondent(item: EntranceCorrespondenceItem) {
  shownQuestionId.value = item.question_id
  shownTitle.value = `相近题 · ${item.paper_title} 第 ${item.question_number} 题`
}
async function loadCorrespondence(tier: 'A' | 'B') {
  const id = occ.value?.question_id
  if (id == null) return
  corrTier.value = tier
  corrState.value = 'loading'
  try {
    const result = await questionBankApi.entranceCorrespondence(id, tier)
    corrItems.value = result.items
    corrState.value = 'ready'
  } catch { corrState.value = 'error' }
}
function displayName(name: string): string {
  return name.replace(/^\s*[\d☆]+(?:[.．]\d+)*[、.．]?\s*/, '').replace(/^题型[·：:]\s*/, '')
}
</script>
<template>
  <aside v-if="row" class="entrance-detail" aria-live="polite">
    <h2>{{ displayName(row.name) }}<small v-if="row.type_pending"> · 题型待归类</small></h2>
    <div class="entrance-detail__tags">
      <span v-if="row.type_pending" class="entrance-tag is-gone">题型待归类</span>
      <span v-for="tag in row.tags" :key="tag" class="entrance-tag" :class="{ 'is-hot': tag === 'all_years' || tag === 'high_points', 'is-new': tag === 'new_in_newest', 'is-gone': tag === 'absent_in_newest' }">{{ tagLabel(tag) }}</span>
    </div>
    <div v-if="row.occurrences.length > 1" class="entrance-detail__occ">
      <button v-for="o in row.occurrences" :key="`${o.paper_id}:${o.question_id}`" type="button" :class="{ 'is-on': occ?.question_id === o.question_id }" @click="choose(o)">{{ o.year }} {{ o.position }}</button>
    </div>
    <header class="entrance-detail__head">
      <h3>{{ backToReference ? shownTitle : `${occ?.year ?? ''} ${occ?.position ?? ''}` }}</h3>
      <div class="entrance-detail__actions">
        <AppButton v-if="backToReference" variant="ghost" size="small" @click="shownQuestionId = null">回到参照题</AppButton>
        <AppButton variant="secondary" size="small" @click="toggleBasket">{{ inBasket ? '移出试卷篮' : '加入试卷篮' }}</AppButton>
      </div>
    </header>
    <StatePanel v-if="detailState === 'loading'" kind="loading" title="正在读取题目" />
    <StatePanel v-else-if="detailState === 'error'" kind="error" title="题目读取失败"><AppButton @click="loadDetail">重试</AppButton></StatePanel>
    <template v-else-if="detail">
      <QuestionContentRenderer :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text" />
      <button type="button" class="entrance-detail__answer" :aria-expanded="answerOpen" @click="answerOpen = !answerOpen">答案与解析 {{ answerOpen ? '▲' : '▼' }}</button>
      <div v-if="answerOpen" class="entrance-detail__answer-body"><QuestionContentRenderer :blocks="detail.rich_content.answer_blocks" :fallback="detail.answer_text ?? '答案暂未录入'" /></div>
    </template>
    <template v-if="!backToReference && cell">
      <h3>考查内容</h3>
      <p class="entrance-detail__sections">
        <span v-for="s in cell.sections" :key="s.key" class="entrance-state" :class="sectionClass(s.volume_id)">{{ s.name }}<template v-if="s.volume_id">（{{ volumeLabel(s.volume_id) }}）</template></span>
        <small v-if="row.home_volume_id" class="entrance-detail__meta">题型属于 {{ volumeLabel(row.home_volume_id) }}</small>
      </p>
    </template>
    <template v-if="!backToReference">
      <h3>同型练习题</h3>
      <template v-if="row.kind === 'knowledge'"><p class="entrance-detail__meta">题型待归类，暂无同型题。</p></template>
      <template v-else>
        <div class="entrance-detail__tabs">
          <button type="button" :class="{ 'is-on': sameTab === 'ordinary' }" @click="sameTab = 'ordinary'">普通试卷 {{ sameCounts?.ordinary ?? 0 }}</button>
          <button type="button" :class="{ 'is-on': sameTab === 'entrance' }" @click="sameTab = 'entrance'">其他中考卷 {{ sameCounts?.entrance ?? 0 }}</button>
        </div>
        <p class="entrance-detail__meta">难度与 {{ occ?.year }} {{ occ?.position }}（{{ occ?.difficulty ?? '待核对' }}）比较，相差不超过 0.8 记为相当。</p>
        <StatePanel v-if="sameState === 'loading'" kind="loading" title="正在读取" />
        <StatePanel v-else-if="sameState === 'error'" kind="error" title="读取失败"><AppButton size="small" @click="loadSame">重试</AppButton></StatePanel>
        <ul v-else class="entrance-detail__list">
          <li v-for="item in (sameTab === 'ordinary' ? sameOrdinary : sameEntrance)" :key="item.question_id">
            <button type="button" @click="showSame(item)">{{ item.paper_title }} · 第 {{ item.question_number }} 题<small v-if="item.difficulty != null">（难度 {{ item.difficulty }}）</small></button>
            <span class="entrance-detail__rel" :class="relationClass(item)">{{ relationText(item) }}</span>
          </li>
          <li v-if="!(sameTab === 'ordinary' ? sameOrdinary : sameEntrance).length" class="entrance-detail__meta">暂无同型题。</li>
        </ul>
      </template>
      <details class="entrance-detail__corr">
        <summary>相近题</summary>
        <p class="entrance-detail__meta">外地中考题按三档对应中的前两档列出，仅供浏览与人工选入。</p>
        <button v-for="tier in (['A', 'B'] as const)" :key="tier" type="button" class="entrance-detail__corr-btn" :class="{ 'is-on': corrTier === tier }" @click="loadCorrespondence(tier)">{{ tier === 'A' ? 'A 同位同考' : 'B 同考点' }}</button>
        <StatePanel v-if="corrState === 'loading'" kind="loading" title="正在读取" />
        <StatePanel v-else-if="corrState === 'error'" kind="error" title="读取失败" />
        <ul v-else-if="corrTier" class="entrance-detail__list">
          <li v-for="item in corrItems" :key="item.question_id">
            <button type="button" @click="showCorrespondent(item)">{{ item.paper_title }} · 第 {{ item.question_number }} 题<small>（{{ item.region }} · {{ item.year }}）</small></button>
            <small class="entrance-detail__meta">{{ item.reason }}</small>
          </li>
          <li v-if="!corrItems.length" class="entrance-detail__meta">这一档没有匹配的外地题。</li>
        </ul>
      </details>
    </template>
  </aside>
  <aside v-else class="entrance-detail entrance-detail--empty">
    <p class="entrance-detail__meta">点左侧题型或格子查看题面与同型题。</p>
  </aside>
</template>
<style scoped>
.entrance-detail h2 { font-size: 17px; margin: 0; }
.entrance-detail h3 { font-size: 14px; margin: 16px 0 6px; }
.entrance-detail__meta { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.entrance-detail__tags { margin: 6px 0 2px; }
.entrance-tag { display: inline-block; padding: 0 6px; margin: 1px 4px 1px 0; border-radius: 10px; font-size: var(--font-size-caption); line-height: 18px; background: var(--color-info-subtle); color: var(--color-info); white-space: nowrap; }
.entrance-tag.is-hot { background: var(--color-danger-subtle); color: var(--color-danger); }
.entrance-tag.is-new { background: var(--color-accent-subtle); color: var(--color-accent); }
.entrance-tag.is-gone { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-detail__occ { display: flex; gap: 6px; flex-wrap: wrap; margin: 8px 0; }
.entrance-detail__occ button { font: inherit; font-size: var(--font-size-caption); padding: 2px 8px; border: 1px solid var(--color-border-default); border-radius: 4px; background: var(--color-bg-surface); cursor: pointer; }
.entrance-detail__occ button.is-on { border-color: var(--color-accent); color: var(--color-accent); }
.entrance-detail__head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 8px; }
.entrance-detail__head h3 { margin: 0; }
.entrance-detail__actions { display: flex; gap: 8px; }
.entrance-detail__answer { margin: 10px 0 0; padding: 4px 0; background: none; border: none; color: var(--color-accent); cursor: pointer; font: inherit; }
.entrance-detail__sections { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; margin: 0; }
.entrance-state { display: inline-block; padding: 0 6px; border-radius: 4px; font-size: var(--font-size-caption); }
.entrance-state.is-learned { background: var(--color-success-subtle); color: var(--color-success); }
.entrance-state.is-partial { background: var(--color-warning-subtle); color: var(--color-warning); }
.entrance-state.is-unlearned, .entrance-state.is-unknown { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-detail__tabs { display: flex; gap: 6px; margin-bottom: 6px; }
.entrance-detail__tabs button { font: inherit; font-size: var(--font-size-caption); padding: 2px 10px; border: 1px solid var(--color-border-default); border-radius: 14px; background: var(--color-bg-surface); cursor: pointer; }
.entrance-detail__tabs button.is-on { border-color: var(--color-accent); color: var(--color-accent); background: var(--color-accent-subtle); }
.entrance-detail__list { list-style: none; padding: 0; margin: 0; }
.entrance-detail__list li { display: flex; justify-content: space-between; gap: 8px; padding: 6px 0; border-bottom: 1px solid var(--color-border-subtle); font-size: 13px; align-items: baseline; }
.entrance-detail__list button { background: none; border: none; padding: 0; color: var(--color-accent); cursor: pointer; text-align: left; font: inherit; }
.entrance-detail__list button small, .entrance-detail__list li > small { color: var(--color-text-secondary); }
.entrance-detail__rel { white-space: nowrap; font-size: var(--font-size-caption); }
.entrance-detail__rel.is-eq { color: var(--color-success); }
.entrance-detail__rel.is-up { color: var(--color-danger); }
.entrance-detail__rel.is-down { color: var(--color-info); }
.entrance-detail__corr { margin-top: 14px; }
.entrance-detail__corr summary { cursor: pointer; color: var(--color-accent); font-size: 13px; }
.entrance-detail__corr-btn { margin: 6px 6px 6px 0; padding: 4px 10px; border: 1px solid var(--color-border-default); border-radius: 4px; background: none; cursor: pointer; font: inherit; font-size: var(--font-size-caption); }
.entrance-detail__corr-btn.is-on { border-color: var(--color-accent); }
</style>
