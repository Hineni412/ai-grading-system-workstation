<script setup lang="ts">
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import { ChevronDown } from '@lucide/vue'
import { computed, nextTick, ref, watch } from 'vue'
import { questionBankApi } from '../../api/question-bank'
import type {
  EntranceCell, EntranceCorrespondenceItem, EntranceSameTypeItem,
  EntranceTypeOccurrence, EntranceTypeRow, QuestionBankDetail,
} from '../../api/question-bank'
import { useQuestionCardActions } from './useQuestionCardActions'
import { moveChoice } from './question-navigation'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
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
const { isInBasket, toggleBasket } = useQuestionCardActions()
const detailPane = ref<HTMLElement | null>(null)
let returnTarget: HTMLElement | null = null
let corrToken = 0
const TAG_TEXT: Record<string, string> = {
  fixed_position: '题位固定', high_points: '高分值', difficulty_up: '难度上升',
}
const occ = computed(() => props.occurrence)
watch(() => props.occurrence?.question_id, () => {
  shownQuestionId.value = null
  returnTarget = null
  corrToken++
  corrTier.value = null
  corrState.value = 'idle'
  corrItems.value = []
})
const shownQuestionId = ref<number | null>(null)
const shownTitle = ref('')
const shownQid = computed(() => shownQuestionId.value ?? occ.value?.question_id ?? null)
const detail = ref<QuestionBankDetail | null>(null)
const detailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const sameItems = ref<EntranceSameTypeItem[]>([])
const sameState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const sameTab = ref<'ordinary' | 'entrance'>('ordinary')
const corrTier = ref<'A' | 'B' | null>(null)
const corrItems = ref<EntranceCorrespondenceItem[]>([])
const corrState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
let token = 0
const sharedPosition = computed(() => {
  const occurrences = props.row?.occurrences ?? []
  const position = occurrences[0]?.position
  return position && occurrences.every(item => item.position === position) ? position : null
})
const inBasket = computed(() => shownQid.value != null && isInBasket(shownQid.value))
const backToReference = computed(() => shownQuestionId.value != null)
const sameCounts = computed(() => props.row?.same_type_counts ?? null)
const sameOrdinary = computed(() => sameItems.value.filter(item => item.kind === 'ordinary'))
const sameEntrance = computed(() => sameItems.value.filter(item => item.kind === 'entrance'))

async function loadDetail() {
  const id = shownQid.value
  const my = ++token
  if (id == null) { detail.value = null; detailState.value = 'idle'; return }
  detailState.value = 'loading'
  try {
    const value = await questionBankApi.getQuestion(id)
    if (my === token) { detail.value = value; detailState.value = 'ready' }
  } catch { if (my === token) detailState.value = 'error' }
}
let sameToken = 0
async function loadSame() {
  const id = props.occurrence?.question_id
  const my = ++sameToken
  if (id == null || props.row?.kind !== 'type') { sameItems.value = []; sameState.value = 'idle'; return }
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
watch(shownQid, () => { void loadDetail() }, { immediate: true })
watch(() => props.occurrence?.question_id, () => { void loadSame() }, { immediate: true })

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
function choose(occurrence: EntranceTypeOccurrence) {
  if (occurrence.question_id === occ.value?.question_id) shownQuestionId.value = null
  emit('select', occurrence)
}

function openRelated(id: number, event: Event) {
  returnTarget = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  shownQuestionId.value = id
  void nextTick(() => {
    const pane = detailPane.value
    pane?.closest('.entrance-profile__detail')?.scrollTo({ top: 0 })
    pane?.querySelector<HTMLButtonElement>('.entrance-detail__intro .entrance-detail__line button')?.focus()
  })
}

function returnToReference() {
  shownQuestionId.value = null
  void nextTick(() => {
    returnTarget?.focus()
    returnTarget = null
  })
}

function showSame(item: EntranceSameTypeItem, event: Event) {
  openRelated(item.question_id, event)
  shownTitle.value = `同型题 · ${item.paper_title} 第 ${item.question_number} 题 · ${relationText(item)}`
}
function showCorrespondent(item: EntranceCorrespondenceItem, event: Event) {
  openRelated(item.question_id, event)
  shownTitle.value = `相近题 · ${item.paper_title} 第 ${item.question_number} 题`
}
async function loadCorrespondence(tier: 'A' | 'B') {
  const id = occ.value?.question_id
  if (id == null) return
  const request = ++corrToken
  corrTier.value = tier
  corrState.value = 'loading'
  try {
    const result = await questionBankApi.entranceCorrespondence(id, tier)
    if (request !== corrToken) return
    corrItems.value = result.items
    corrState.value = 'ready'
  } catch { if (request === corrToken) corrState.value = 'error' }
}
function displayName(name: string): string {
  return name.replace(/^\s*[\d☆]+(?:[.．]\d+)*[、.．]?\s*/, '').replace(/^题型[·：:]\s*/, '')
}
</script>
<template>
  <aside v-if="row" ref="detailPane" class="entrance-detail" aria-live="polite">
    <header class="entrance-detail__intro">
      <h2>{{ displayName(row.name) }}</h2>
      <div v-if="row.type_pending || row.tags.length" class="entrance-detail__tags">
        <span v-if="row.type_pending" class="entrance-tag is-gone">题型待归类</span>
        <span v-for="tag in row.tags" :key="tag" class="entrance-tag" :class="{ 'is-hot': tag === 'all_years' || tag === 'high_points', 'is-new': tag === 'new_in_newest', 'is-gone': tag === 'absent_in_newest' }">{{ tagLabel(tag) }}</span>
      </div>
      <div v-if="row.occurrences.length > 1" class="entrance-detail__occ" role="group" aria-label="参照题位" @keydown="moveChoice($event, 'horizontal')">
        <span v-if="sharedPosition" class="entrance-detail__meta">{{ sharedPosition }}</span>
        <AppButton v-for="o in row.occurrences" :key="`${o.paper_id}:${o.question_id}`" variant="secondary" size="small"
          :class="{ 'is-selected': occ?.question_id === o.question_id }" :aria-pressed="occ?.question_id === o.question_id"
          :aria-label="`${o.year} · ${o.position}`" @click="choose(o)">
          {{ sharedPosition ? o.year : `${o.year} · ${o.position}` }}
        </AppButton>
      </div>
      <p v-else-if="!backToReference && occ" class="entrance-detail__meta">{{ occ.year }} · {{ occ.position }}</p>
      <div v-if="backToReference" class="entrance-detail__line">
        <h3>{{ shownTitle }}</h3>
        <AppButton variant="ghost" size="small" @click="returnToReference">回到参照题</AppButton>
      </div>
    </header>
    <StatePanel v-if="detailState === 'loading'" kind="loading" title="正在读取题目" compact />
    <StatePanel v-else-if="detailState === 'error'" kind="error" title="题目读取失败" retry-label="重试" compact @retry="loadDetail" />
    <QuestionContentRenderer v-else-if="detail" :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text" />
    <div v-if="shownQid != null" class="entrance-detail__actions">
      <QuestionAnswerPreview v-if="detailState === 'ready' && detail" caption="答案" size="small" :title="`第 ${detail.question_number || detail.id} 题`" :question="detail" />
      <QuestionBasketButton variant="secondary" size="small" :caption="inBasket ? '已入篮' : '入篮'" :pressed="inBasket" @click="toggleBasket(shownQid)" />
    </div>
    <section v-if="!backToReference && cell && (cell.sections.length || row.home_volume_id)" class="entrance-detail__section">
      <header class="entrance-detail__line">
        <h3>考查内容</h3>
        <span v-if="row.home_volume_id" class="entrance-detail__meta">题型所属 {{ volumeLabel(row.home_volume_id) }}</span>
      </header>
      <p v-if="cell.sections.length" class="entrance-detail__sections">
        <span v-for="s in cell.sections" :key="s.key" class="entrance-state" :class="sectionClass(s.volume_id)">{{ s.name }}<template v-if="s.volume_id">（{{ volumeLabel(s.volume_id) }}）</template></span>
      </p>
    </section>
    <section v-show="!backToReference" class="entrance-detail__section">
      <header class="entrance-detail__line">
        <h3>同型练习题</h3>
        <AppHelpTooltip v-if="row.kind === 'type'" label="同型题难度比较">
          <p v-if="occ?.difficulty != null">参照题为 {{ occ.year }} 年{{ occ.position }}，难度 {{ occ.difficulty }}。</p>
          <p>以所选参照题为基准，难度差在 0.8 以内记为相当。</p>
        </AppHelpTooltip>
      </header>
      <p v-if="row.kind === 'knowledge'" class="entrance-detail__meta">题型待归类，暂无同型题。</p>
      <template v-else>
        <div class="app-segmented entrance-detail__tabs" role="group" aria-label="同型题来源" @keydown="moveChoice($event, 'horizontal')">
          <button type="button" :aria-pressed="sameTab === 'ordinary'" @click="sameTab = 'ordinary'">普通试卷 {{ sameCounts?.ordinary ?? 0 }}</button>
          <button type="button" :aria-pressed="sameTab === 'entrance'" @click="sameTab = 'entrance'">其他中考卷 {{ sameCounts?.entrance ?? 0 }}</button>
        </div>
        <StatePanel v-if="sameState === 'loading'" kind="loading" title="正在读取同型题" compact />
        <StatePanel v-else-if="sameState === 'error'" kind="error" title="同型题读取失败" retry-label="重试" compact @retry="loadSame" />
        <ul v-else class="entrance-detail__list">
          <li v-for="item in (sameTab === 'ordinary' ? sameOrdinary : sameEntrance)" :key="item.question_id">
            <button class="app-text-action" type="button" @click="showSame(item, $event)">{{ item.paper_title }} · 第 {{ item.question_number }} 题<small v-if="item.difficulty != null">（难度 {{ item.difficulty }}）</small></button>
            <span class="entrance-detail__rel" :class="relationClass(item)">{{ relationText(item) }}</span>
          </li>
        </ul>
        <p v-if="sameState === 'ready' && !(sameTab === 'ordinary' ? sameOrdinary : sameEntrance).length" class="entrance-detail__meta">暂无同型题。</p>
      </template>
      <details class="entrance-detail__corr">
        <summary><ChevronDown :size="14" aria-hidden="true" />外地中考相近题</summary>
        <div class="entrance-detail__actions" role="group" aria-label="相近题档位" @keydown="moveChoice($event, 'horizontal')">
          <AppButton v-for="tier in (['A', 'B'] as const)" :key="tier" variant="secondary" size="small"
            :class="{ 'is-selected': corrTier === tier }" :aria-pressed="corrTier === tier"
            @click="loadCorrespondence(tier)">{{ tier === 'A' ? 'A 同位同考' : 'B 同考点' }}</AppButton>
        </div>
        <StatePanel v-if="corrState === 'loading'" kind="loading" title="正在读取相近题" compact />
        <StatePanel v-else-if="corrState === 'error'" kind="error" title="相近题读取失败" retry-label="重试" compact @retry="corrTier && loadCorrespondence(corrTier)" />
        <ul v-else-if="corrTier && corrItems.length" class="entrance-detail__list entrance-detail__list--correspondence">
          <li v-for="item in corrItems" :key="item.question_id">
            <button class="app-text-action" type="button" @click="showCorrespondent(item, $event)">{{ item.paper_title }} · 第 {{ item.question_number }} 题<small>（{{ item.region }} · {{ item.year }}）</small></button>
            <small class="entrance-detail__meta">{{ item.reason }}</small>
          </li>
        </ul>
        <p v-else-if="corrTier" class="entrance-detail__meta">这一档没有匹配的外地题。</p>
      </details>
    </section>
  </aside>
  <aside v-else class="entrance-detail entrance-detail--empty">
    <p class="entrance-detail__meta">选择题型或题位看题。</p>
  </aside>
</template>
<style scoped>
.entrance-detail :is(h2, h3) { margin: 0; font-weight: var(--font-weight-semibold); line-height: var(--line-height-tight); overflow-wrap: anywhere; }
.entrance-detail h2 { font-size: var(--font-size-h3); }
.entrance-detail h3 { font-size: var(--font-size-body); }
.entrance-detail__intro { display: grid; gap: var(--space-2); margin-block-end: var(--space-3); }
.entrance-detail__meta { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.entrance-detail__tags, .entrance-detail__occ, .entrance-detail__actions, .entrance-detail__line { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.entrance-detail__tags { gap: var(--space-1); }
.entrance-detail__actions { margin-block-start: var(--space-2); }
.entrance-detail__section { margin-block-start: var(--space-3); padding-block-start: var(--space-2); border-block-start: 1px solid var(--color-border-subtle); }
.entrance-detail__section > .entrance-detail__line { min-height: var(--control-height-small); margin-block-end: var(--space-1); }
.entrance-tag { padding: 1px 6px; border-radius: var(--radius-control); font-size: var(--font-size-caption); background: var(--color-info-subtle); color: var(--color-info); white-space: nowrap; }
.entrance-tag.is-hot { background: var(--color-danger-subtle); color: var(--color-danger); }
.entrance-tag.is-new { background: var(--color-accent-subtle); color: var(--color-accent); }
.entrance-tag.is-gone { background: var(--color-bg-subtle); color: var(--color-text-secondary); }
.entrance-detail__sections { display: flex; flex-wrap: wrap; gap: var(--space-1); align-items: center; margin: 0; }
.entrance-state { padding: 2px var(--space-2); border-radius: var(--radius-control); font-size: var(--font-size-caption); overflow-wrap: anywhere; }
.entrance-state.is-learned { background: var(--color-success-subtle); color: var(--color-success); }
.entrance-state.is-unlearned { background: var(--color-bg-subtle); color: var(--color-text-secondary); }
.entrance-detail__tabs { max-width: 100%; flex-wrap: wrap; margin-block-end: var(--space-2); }
.entrance-detail__list { list-style: none; padding: 0; margin: 0; }
.entrance-detail__list li { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: baseline; gap: var(--space-2); padding-block: var(--space-1); border-bottom: 1px solid var(--color-border-subtle); font-size: var(--font-size-dense); }
.entrance-detail__list--correspondence li { grid-template-columns: minmax(0, 1fr); gap: 0; }
.entrance-detail__list button { min-height: var(--control-height-small); padding: var(--space-1) var(--space-2); text-align: left; overflow-wrap: anywhere; }
.entrance-detail__list button small { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.entrance-detail__rel { white-space: nowrap; font-size: var(--font-size-caption); }
.entrance-detail__rel.is-eq { color: var(--color-success); }
.entrance-detail__rel.is-up { color: var(--color-danger); }
.entrance-detail__rel.is-down { color: var(--color-info); }
.entrance-detail__corr { margin-block-start: var(--space-2); }
.entrance-detail__corr summary {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  width: fit-content;
  min-height: var(--control-height-small);
  padding: var(--space-1) var(--space-3);
  border-radius: var(--radius-control);
  background: var(--color-accent-subtle);
  color: var(--color-accent-active);
  font-size: var(--font-size-dense);
  cursor: pointer;
}
.entrance-detail__corr summary:hover { box-shadow: inset 0 0 0 1px var(--color-accent); }
.entrance-detail__corr[open] summary svg { transform: rotate(180deg); }
.entrance-detail__corr > .entrance-detail__meta { margin-block-start: var(--space-2); }
.entrance-detail :is(summary, .entrance-detail__tabs button, .entrance-detail__list button):focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
</style>
