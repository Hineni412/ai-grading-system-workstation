<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  questionBankApi,
  type EntranceCell,
  type EntranceCorrespondenceItem,
  type EntranceProfileReport,
  type QuestionBankDetail,
} from '../../api/question-bank'
import { useQuestionBankStore } from '../../stores/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useAssemblyStore } from '../../stores/assembly'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{ compact?: boolean }>()
const bank = useQuestionBankStore()
const scope = useCurriculumScopeStore()
const assembly = useAssemblyStore()
const summary = ref<Awaited<ReturnType<typeof bank.loadExamReference>> | null>(null)
const data = ref<EntranceProfileReport | null>(null)
const error = ref('')
const loading = ref(false)
let controller: AbortController | null = null

async function load() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const volume = props.compact ? undefined : scope.selectedVolumeId ?? undefined
  error.value = ''
  if (!props.compact && !volume) { loading.value = false; data.value = null; return }
  loading.value = true
  try {
    if (props.compact) {
      const result = await bank.loadExamReference(volume, request.signal)
      if (!request.signal.aborted) summary.value = result
    } else {
      const cached = bank.entranceProfiles.get(volume!)
      if (cached) data.value = cached
      const result = await bank.loadEntranceProfile(volume!, request.signal)
      if (!request.signal.aborted) data.value = result
    }
  } catch (e) {
    if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '读取中考考情失败'
  } finally { if (!request.signal.aborted) loading.value = false }
}
watch([() => scope.selectedVolumeId, () => bank.readRevision], () => void load(), { immediate: true })
onBeforeUnmount(() => controller?.abort())

const usedPapers = computed(() => data.value?.reference.used ?? [])
const years = computed(() => data.value?.used_years ?? [])
const formOrder = ['选择', '填空', '解答']
const collapsed = computed(() => scope.selectedVolumeId !== 'bnu24-math-g9-lower')
const crossVolume = computed(() => new Set(data.value?.cross_volume_question_ids ?? []))
const scopeById = computed(() => new Map((data.value?.scope ?? []).map(v => [v.id, v])))

function cellOf(row: EntranceProfileReport['positions'][number], pid: number): EntranceCell | null {
  return row.cells[String(pid)] ?? null
}
function structureOf(pid: number, form: string) {
  return data.value?.structure[String(pid)]?.[form] ?? { count: 0, points: 0 }
}
const wide = ref(globalThis.matchMedia?.('(min-width: 1200px)').matches ?? false)
const media = globalThis.matchMedia?.('(min-width: 1200px)')
media?.addEventListener?.('change', (e: MediaQueryListEvent) => { wide.value = e.matches })

function displayName(name: string): string {
  return name.replace(/^\s*[\d☆]+(?:[.．]\d+)*[、.．]?\s*/, '')
}
function cellName(cell: EntranceCell): string {
  return displayName(cell.primary_type?.name || cell.sections[0]?.name || '题型待归类')
}
function presenceText(topic: { years: number[]; paper_count: number }): string {
  if (years.value.length < 2) return '本卷出现'
  return `${years.value.length} 年中 ${topic.years.length} 年出现`
}

// ---- in-page question viewer ----
const viewerIds = ref<number[]>([])
const viewerIndex = ref(0)
const viewerTitle = ref('')
const detail = ref<QuestionBankDetail | null>(null)
const detailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const showAnswer = ref(false)
const corrTier = ref<'A' | 'B' | 'C' | null>(null)
const corrItems = ref<EntranceCorrespondenceItem[]>([])
const corrState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const corrRefQid = ref<number | null>(null)
let detailToken = 0

const viewerQid = computed(() => viewerIds.value[viewerIndex.value] ?? null)
const inBasket = computed(() => viewerQid.value != null && assembly.draft.basket_ids.includes(viewerQid.value))
const viewerEl = ref<HTMLElement | null>(null)
const viewerHeading = ref<HTMLElement | null>(null)
let lastTrigger: HTMLElement | null = null

async function openViewer(ids: number[], title: string, index = 0) {
  if (document.activeElement instanceof HTMLElement) lastTrigger = document.activeElement
  viewerIds.value = ids
  viewerTitle.value = displayName(title)
  viewerIndex.value = index
  corrTier.value = null
  corrItems.value = []
  await loadDetail()
  await nextTick()
  if (!wide.value) viewerEl.value?.scrollIntoView({ block: 'start' })
  viewerHeading.value?.focus()
}
async function loadDetail() {
  const id = viewerQid.value
  if (id == null) { detail.value = null; detailState.value = 'idle'; return }
  const token = ++detailToken
  detailState.value = 'loading'
  try {
    const value = await questionBankApi.getQuestion(id)
    if (token !== detailToken) return
    detail.value = value
    detailState.value = 'ready'
  } catch { if (token === detailToken) detailState.value = 'error' }
}
function closeViewer() {
  viewerIds.value = []
  corrTier.value = null
  lastTrigger?.focus()
  lastTrigger = null
}
async function stepViewer(delta: number) {
  const next = viewerIndex.value + delta
  if (next < 0 || next >= viewerIds.value.length) return
  viewerIndex.value = next
  corrTier.value = null
  await loadDetail()
}
async function loadCorrespondence(tier: 'A' | 'B' | 'C') {
  const id = viewerQid.value
  if (id == null) return
  corrTier.value = tier
  corrState.value = 'loading'
  try {
    const result = await questionBankApi.entranceCorrespondence(id, tier)
    corrItems.value = result.items
    corrRefQid.value = id
    corrState.value = 'ready'
  } catch { corrState.value = 'error' }
}
async function openCorrespondent(item: EntranceCorrespondenceItem) {
  await openViewer([item.question_id], `${item.paper_title} · 第 ${item.question_number} 题`)
}
async function toggleBasket() {
  if (viewerQid.value == null) return
  if (assembly.loadState === 'idle') await assembly.load()
  if (inBasket.value) await assembly.removeQuestion(viewerQid.value)
  else await assembly.addQuestions([viewerQid.value])
}
function onCellKeydown(event: KeyboardEvent, ids: number[], title: string) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    void openViewer(ids, title)
  }
}
</script>

<template>
  <aside v-if="compact" class="exam-reference-note" aria-live="polite">
    <span v-if="loading">正在读取中考参照…</span>
    <span v-else-if="error">中考参照读取失败 <AppButton variant="ghost" size="small" @click="load">重试</AppButton></span>
    <RouterLink v-else-if="summary?.active" :to="{ path: '/question-bank', query: { tab: 'entrance' } }">深圳中考参照 · {{ summary.paper_count }} 套<span v-if="summary.pending_year_count"> · {{ summary.pending_year_count }} 套年份待核对</span></RouterLink>
    <RouterLink v-else :to="{ path: '/question-bank', query: { tab: 'paper' } }">尚未设置中考参照 · 到试卷库星标深圳中考卷</RouterLink>
  </aside>
  <section v-else class="entrance-profile" aria-label="中考考情">
    <header class="entrance-profile__header">
      <h2>中考考情</h2>
      <RouterLink class="entrance-profile__manage" :to="{ query: { tab: 'paper' } }">星标管理</RouterLink>
    </header>
    <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="在左侧当前考试中选择学期，查看累计学期范围内的中考考情。" />
    <StatePanel v-else-if="loading && !data" kind="loading" title="正在读取中考考情" />
    <StatePanel v-else-if="error" kind="error" :title="error"><AppButton @click="load">重试</AppButton></StatePanel>
    <StatePanel v-else-if="!usedPapers.length" kind="empty" title="先星标深圳中考真题卷" description="去重后取最近 3 个年份已知的套卷参加分析；其余星标卷列在下方并注明原因。" />
    <template v-else-if="data">
    <div class="entrance-profile__layout">
      <div class="entrance-profile__analysis">
      <p class="entrance-profile__meta">
        学期范围：{{ data.scope.map(v => v.label).join('、') }}（先本学期，后此前学期）
        · 参照样本：{{ usedPapers.map(p => `${p.title}（${p.year ?? '年份待核对'}${p.is_recall ? '·回忆版' : ''}）`).join('、') }}
        <template v-if="data.reference.unused.length">
          · 未纳入：{{ data.reference.unused.map(p => `${p.title}（${p.reason}）`).join('、') }}
        </template>
      </p>
      <p v-if="data.gaps.missing_type || data.gaps.missing_knowledge || data.gaps.missing_difficulty || data.gaps.missing_points || data.gaps.pending_years" class="entrance-profile__meta" role="status">
        资料缺口：{{ [
          data.gaps.missing_type ? `${data.gaps.missing_type} 题缺题型` : '',
          data.gaps.missing_knowledge ? `${data.gaps.missing_knowledge} 题缺直接知识` : '',
          data.gaps.missing_difficulty ? `${data.gaps.missing_difficulty} 题缺难度` : '',
          data.gaps.missing_points ? `${data.gaps.missing_points} 题分值待核对` : '',
          data.gaps.pending_years ? `${data.gaps.pending_years} 套年份待核对` : '',
        ].filter(Boolean).join('；') }}
      </p>

      <section aria-label="卷面结构">
        <h3>卷面结构</h3>
        <table class="entrance-profile__table">
          <thead><tr><th>年份</th><th v-for="form in formOrder" :key="form">{{ form }}（题数/分值）</th><th>总分</th></tr></thead>
          <tbody>
            <tr v-for="paper in usedPapers" :key="paper.id">
              <th>{{ paper.year ?? '年份待核对' }}<template v-if="paper.is_recall"> · 回忆版</template></th>
              <td v-for="form in formOrder" :key="form">{{ structureOf(paper.id, form).count }} / {{ structureOf(paper.id, form).points }}</td>
              <td>{{ paper.total_points }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <details class="entrance-profile__positions" :open="!collapsed">
        <summary><h3>题位对照</h3><span>按作答形式对齐各年题位；点单元格看题</span></summary>
        <table class="entrance-profile__table entrance-profile__table--positions">
          <thead><tr><th>题位</th><th v-for="paper in usedPapers" :key="paper.id">{{ paper.year }}</th></tr></thead>
          <tbody>
            <tr v-for="row in data.positions" :key="row.key">
              <th>{{ row.label }}</th>
              <td v-for="paper in usedPapers" :key="paper.id">
                <template v-if="cellOf(row, paper.id)">
                  <button type="button" class="entrance-cell" :class="`is-${cellOf(row, paper.id)!.learned}`"
                    tabindex="0"
                    @click="openViewer([cellOf(row, paper.id)!.question_id], `${paper.year} ${row.label}`)"
                    @keydown="onCellKeydown($event, [cellOf(row, paper.id)!.question_id], `${paper.year} ${row.label}`)">
                    <span class="entrance-cell__name">{{ cellName(cellOf(row, paper.id)!) }}</span>
                    <small>难度 {{ cellOf(row, paper.id)!.difficulty ?? '待核对' }} · {{ cellOf(row, paper.id)!.points ?? '分值待核对' }} 分<template v-if="cellOf(row, paper.id)!.learned === 'partial'"> · 含未学内容</template><template v-if="cellOf(row, paper.id)!.learned === 'unlearned'"> · 未学</template></small>
                    <small v-if="cellOf(row, paper.id)!.correspondence.A || cellOf(row, paper.id)!.correspondence.B || cellOf(row, paper.id)!.correspondence.C">外地同类 A {{ cellOf(row, paper.id)!.correspondence.A }} / B {{ cellOf(row, paper.id)!.correspondence.B }} / C {{ cellOf(row, paper.id)!.correspondence.C }}</small>
                  </button>
                </template>
              </td>
            </tr>
          </tbody>
        </table>
      </details>

      <section aria-label="考点延续与变化">
        <h3>考点延续与变化</h3>
        <p class="entrance-profile__meta">同一道题可能命中多个知识专题，专题题次可以重复；整页题次不按各学期相加。</p>
        <section v-for="vol in data.scope" :key="vol.id" class="entrance-topics">
          <h4>{{ vol.label }}<small v-if="!vol.learned"> · 未学范围</small></h4>
          <p v-if="!(data.topics[vol.id] ?? []).length" class="entrance-profile__meta">本册没有直接命中的参考题次。</p>
          <ul class="entrance-topics__rows">
            <li v-for="topic in data.topics[vol.id] ?? []" :key="`${topic.kind}:${topic.name}`">
              <button type="button" class="entrance-topic" tabindex="0"
                @click="openViewer(topic.question_ids, `${vol.label} · ${topic.name}`)"
                @keydown="onCellKeydown($event, topic.question_ids, `${vol.label} · ${topic.name}`)">
                <span class="entrance-topic__name">{{ displayName(topic.name) }}<small v-if="topic.type_pending"> · 题型待归类</small><small v-if="topic.chapter"> · {{ displayName(topic.chapter) }}</small></span>
                <span class="entrance-topic__dots"><i v-for="year in years" :key="year" :class="{ 'is-on': topic.years.includes(year) }" /></span>
                <small>{{ presenceText(topic) }} · {{ topic.题次 }} 题次 · {{ years.map(y => topic.points_by_year[String(y)] ?? 0).join('/') }} 分<span v-if="topic.status"> · {{ topic.status }}</span></small>
                <small>{{ topic.positions.join('、') }}</small>
              </button>
            </li>
          </ul>
        </section>
      </section>

      </div>
      <div class="entrance-viewer-col">
        <p v-if="!viewerIds.length" class="entrance-viewer-col__hint entrance-profile__meta">点左侧题位或考法，在这里看题面与外地同类题。</p>
      <section v-if="viewerIds.length" ref="viewerEl" class="entrance-viewer" aria-label="题目查看">
        <header class="entrance-viewer__header">
          <h3 ref="viewerHeading" tabindex="-1">{{ viewerTitle }}<small> · {{ viewerIndex + 1 }}/{{ viewerIds.length }}</small></h3>
          <div class="entrance-viewer__actions">
            <AppButton size="small" variant="ghost" :disabled="viewerIndex <= 0" @click="stepViewer(-1)">上一题</AppButton>
            <AppButton size="small" variant="ghost" :disabled="viewerIndex >= viewerIds.length - 1" @click="stepViewer(1)">下一题</AppButton>
            <AppButton size="small" variant="secondary" @click="toggleBasket">{{ inBasket ? '移出试卷篮' : '加入试卷篮' }}</AppButton>
            <AppButton size="small" variant="ghost" @click="closeViewer">关闭</AppButton>
          </div>
        </header>
        <StatePanel v-if="detailState === 'loading'" kind="loading" title="正在读取题目" />
        <StatePanel v-else-if="detailState === 'error'" kind="error" title="题目读取失败"><AppButton @click="loadDetail">重试</AppButton></StatePanel>
        <template v-else-if="detail">
          <QuestionContentRenderer :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text" />
          <button type="button" class="entrance-viewer__answer-toggle" :aria-expanded="showAnswer" @click="showAnswer = !showAnswer">答案与解析 {{ showAnswer ? '▲' : '▼' }}</button>
          <div v-if="showAnswer" class="entrance-viewer__answer">
            <QuestionContentRenderer :blocks="detail.rich_content.answer_blocks" :fallback="detail.answer_text ?? '答案暂未录入'" />
          </div>
          <div class="entrance-viewer__corr">
            <span>外地同类：</span>
            <button v-for="tier in (['A', 'B', 'C'] as const)" :key="tier" type="button" :class="{ 'is-active': corrTier === tier }" @click="loadCorrespondence(tier)">{{ tier === 'A' ? '同位同考' : tier === 'B' ? '同考点' : '同小节' }}</button>
            <StatePanel v-if="corrState === 'loading'" kind="loading" title="正在读取" />
            <StatePanel v-else-if="corrState === 'error'" kind="error" title="读取失败" />
            <ul v-else-if="corrTier && corrRefQid === viewerQid" class="entrance-viewer__corr-list">
              <li v-for="item in corrItems" :key="item.question_id">
                <button type="button" @click="openCorrespondent(item)">{{ item.paper_title }} · 第 {{ item.question_number }} 题<small>（{{ item.region }} · {{ item.year }}）：{{ item.reason }}</small></button>
              </li>
              <li v-if="!corrItems.length" class="entrance-profile__meta">这一档没有匹配的外地题。</li>
            </ul>
          </div>
        </template>
      </section>
      </div>
    </div>
    </template>
  </section>
</template>

<style scoped>
.exam-reference-note { color: var(--color-text-secondary); font-size: 13px; padding: 6px 12px; }
.entrance-profile { padding: 20px; overflow: auto; }
.entrance-profile h2 { font-size: 20px; margin: 0; }
.entrance-profile h3 { font-size: 16px; margin: 20px 0 10px; }
.entrance-profile h4 { font-size: 14px; margin: 16px 0 8px; }
.entrance-profile__header { display: flex; align-items: center; justify-content: space-between; }
.entrance-profile__manage { font-size: 13px; }
.entrance-profile__meta { color: var(--color-text-secondary); line-height: 1.7; font-size: 13px; }
.entrance-profile__table { border-collapse: collapse; width: 100%; font-size: 13px; }
.entrance-profile__table th, .entrance-profile__table td { border: 1px solid var(--color-border-default); padding: 6px 10px; text-align: left; vertical-align: top; }
.entrance-cell { display: flex; flex-direction: column; gap: 2px; width: 100%; padding: 2px; text-align: left; background: none; border: none; cursor: pointer; color: inherit; font: inherit; }
.entrance-cell small { color: var(--color-text-secondary); }
.entrance-cell.is-unlearned { opacity: 0.55; }
.entrance-cell:focus-visible, .entrance-topic:focus-visible { outline: 2px solid var(--color-focus-ring, #2563eb); outline-offset: 1px; }
.entrance-profile__positions summary { cursor: pointer; }
.entrance-profile__positions summary h3 { display: inline; }
.entrance-profile__positions summary span { color: var(--color-text-secondary); font-size: 13px; margin-left: 10px; }
.entrance-topics__rows { list-style: none; padding: 0; margin: 0; }
.entrance-topics__rows > li { border-bottom: 1px solid var(--color-border-default); }
.entrance-topic { display: flex; flex-wrap: wrap; gap: 4px 16px; align-items: baseline; width: 100%; padding: 10px 2px; background: none; border: none; cursor: pointer; color: inherit; font: inherit; text-align: left; }
.entrance-topic__name { font-weight: 600; }
.entrance-topic__dots i { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 4px; background: var(--color-border-default); }
.entrance-topic__dots i.is-on { background: var(--color-primary, #2563eb); }
.entrance-topic small { color: var(--color-text-secondary); }
.entrance-viewer { margin-top: 24px; border-top: 2px solid var(--color-border-default); padding-top: 16px; }
.entrance-viewer__header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.entrance-viewer__actions { display: flex; gap: 8px; }
.entrance-viewer__answer-toggle { margin: 12px 0 0; padding: 6px 0; background: none; border: none; color: var(--color-primary, #2563eb); cursor: pointer; font: inherit; }
.entrance-viewer__corr { margin-top: 16px; }
.entrance-viewer__corr > button { margin: 0 6px 6px 0; padding: 4px 10px; border: 1px solid var(--color-border-default); border-radius: 4px; background: none; cursor: pointer; font: inherit; }
.entrance-viewer__corr > button.is-active { border-color: var(--color-primary, #2563eb); }
.entrance-viewer__corr-list { list-style: none; padding: 0; }
.entrance-viewer__corr-list button { background: none; border: none; padding: 6px 0; color: var(--color-primary, #2563eb); cursor: pointer; text-align: left; font: inherit; }
.entrance-viewer__corr-list small { color: var(--color-text-secondary); }
@media (min-width: 1200px) {
  .entrance-profile__layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 400px); gap: 24px; align-items: start; }
  .entrance-viewer-col { position: sticky; top: 12px; max-height: calc(100vh - 110px); overflow-y: auto; }
  .entrance-viewer { margin-top: 0; border-top: none; padding-top: 0; }
}
@media (max-width: 1199.98px) {
  .entrance-viewer-col__hint { display: none; }
}
@media (max-width: 650px) {
  .entrance-viewer__header { flex-direction: column; align-items: flex-start; }
  .entrance-profile__table { font-size: 12px; }
}
</style>
