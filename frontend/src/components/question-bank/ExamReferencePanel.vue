<script setup lang="ts">
import { Star, TrendingUp } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, defineAsyncComponent, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { examPickerKey } from '../../composables/useSessionSwitch'
import { RouterLink } from 'vue-router'
import { vContentChange } from '../../lib/utils'
import { type EntranceCell, type EntranceProfileReport, type EntranceTypeOccurrence, type EntranceTypeRow, type EntranceLearnedState } from '../../api/question-bank'
import { useQuestionBankStore } from '../../stores/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import EntranceQuestionDetail from './EntranceQuestionDetail.vue'
import { moveChoice } from './question-navigation'

const EntranceTrendReport = defineAsyncComponent(() => import('./EntranceTrendReport.vue'))
const trendsOpen = ref(false)
const examPicker = inject(examPickerKey, ref(false))
let returnFocus: HTMLElement | null = null
let returnScroll: { element: HTMLElement; top: number }[] = []
function openTrends(event: MouseEvent) {
  returnFocus = event.currentTarget as HTMLElement
  returnScroll = []
  let element: HTMLElement | null = returnFocus
  while (element) {
    if (element.scrollHeight > element.clientHeight) returnScroll.push({ element, top: element.scrollTop })
    element = element.parentElement
  }
  trendsOpen.value = true
  void nextTick(() => returnScroll.forEach(item => { item.element.scrollTop = 0 }))
}
async function closeTrends() {
  trendsOpen.value = false
  await nextTick()
  returnScroll.forEach(item => { item.element.scrollTop = item.top })
  returnFocus?.focus({ preventScroll: true })
}

const bank = useQuestionBankStore()
const scope = useCurriculumScopeStore()
const data = ref<EntranceProfileReport | null>(null)
const error = ref('')
const loading = ref(false)
const filter = ref<'all' | EntranceLearnedState>('all')
const showAll = ref(false)
const expandedChanges = ref<Record<string, boolean>>({})
const detailAnchor = ref<HTMLElement | null>(null)
const selected = ref<{ key: string | null; occ: EntranceTypeOccurrence | null }>({ key: null, occ: null })
let controller: AbortController | null = null
let lastVolume: string | undefined

async function load() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const volume = scope.selectedVolumeId ?? undefined
  error.value = ''
  if (!volume) { loading.value = false; data.value = null; return }
  if (volume !== lastVolume) {
    lastVolume = volume
    filter.value = 'all'
    showAll.value = false
    expandedChanges.value = {}
    data.value = null
  }
  loading.value = true
  try {
    const cached = bank.entranceProfiles.get(volume)
    if (cached) data.value = cached
    const result = await bank.loadEntranceProfile(volume, request.signal)
    if (!request.signal.aborted) { data.value = result; ensureSelection() }
  } catch (e) {
    if (!request.signal.aborted) error.value = e instanceof Error ? e.message : '读取中考考情失败'
  } finally { if (!request.signal.aborted) loading.value = false }
}
watch([() => scope.selectedVolumeId, () => bank.readRevision], () => void load(), { immediate: true })
onBeforeUnmount(() => controller?.abort())

const STATE_TEXT: Record<EntranceLearnedState, string> = { learned: '已学', partial: '含后续内容', unlearned: '未学', unknown: '待核对' }
const STATE_CLASS: Record<EntranceLearnedState, string> = { learned: 'is-learned', partial: 'is-partial', unlearned: 'is-unlearned', unknown: 'is-unlearned' }
const usedPapers = computed(() => data.value?.reference.used ?? [])
const usedAsc = computed(() => [...usedPapers.value].sort((a, b) => (a.year ?? 0) - (b.year ?? 0)))
const years = computed(() => data.value?.used_years ?? [])
const multi = computed(() => years.value.length >= 2)
const newestYear = computed(() => years.value.length ? years.value[years.value.length - 1]! : null)
const types = computed(() => data.value?.types ?? [])
const typeByKey = computed(() => new Map(types.value.map(t => [t.key, t])))
const volumeLabel = computed(() => {
  const volume = scope.selectedVolume
  return volume ? `${volume.grade.replace('年级', '')}${volume.semester.startsWith('上') ? '上' : volume.semester.startsWith('下') ? '下' : ''}` : '当前学期'
})
const VOLUME_COLORS = ['var(--color-chart-soft)', 'var(--color-chart-medium)', 'var(--color-chart-strong)', 'var(--color-accent)', 'var(--color-warning-mark)', 'var(--color-danger)', 'var(--color-info)']
const catalog = computed(() => scope.volumes)
const volumeColor = computed(() => {
  const order = new Map(catalog.value.map((v, i) => [v.id, i]))
  return (id: string) => VOLUME_COLORS[(order.get(id) ?? 0) % VOLUME_COLORS.length]
})
const volumeName = computed(() => {
  const map = new Map(catalog.value.map(v => [v.id, `${v.grade.replace('年级', '')}${v.semester.startsWith('上') ? '上' : v.semester.startsWith('下') ? '下' : ''}`]))
  return (id: string) => map.get(id) ?? id
})
const scopeText = computed(() => data.value?.scope.map(volume => volumeName.value(volume.id)).join('、') ?? '')
const volumeOrder = computed(() => new Map(catalog.value.map(v => [v.id, v.order])))
const selectedOrder = computed(() => scope.selectedVolume?.order ?? null)

const filteredTypes = computed(() => filter.value === 'all' ? types.value : types.value.filter(t => t.learned === filter.value))
const shownTypes = computed(() => showAll.value ? filteredTypes.value : filteredTypes.value.slice(0, 10))
const selectedRow = computed(() => selected.value.key ? typeByKey.value.get(selected.value.key) ?? null : null)
watch(filter, () => {
  showAll.value = false
  const rows = shownTypes.value
  if (!rows.length) selected.value = { key: null, occ: null }
  else if (!rows.some(row => row.key === selected.value.key)) selectType(rows[0]!)
})

const strip = computed(() => {
  const d = data.value
  if (!d || !usedAsc.value.length) return null
  const newest = usedAsc.value[usedAsc.value.length - 1]!
  const stats: Record<EntranceLearnedState, { count: number; points: number }> = { learned: { count: 0, points: 0 }, partial: { count: 0, points: 0 }, unlearned: { count: 0, points: 0 }, unknown: { count: 0, points: 0 } }
  for (const row of d.positions) {
    const cell = row.cells[String(newest.id)]
    if (!cell) continue
    const s = stats[cell.learned]
    if (!s) continue
    s.count += 1
    s.points += cell.points ?? 0
  }
  const stable = types.value.filter(t => t.tags.includes('all_years'))
  const stablePoints = stable.reduce((sum, t) => sum + (t.points_by_year[String(newest.year)] ?? 0), 0)
  return {
    newest, stableCount: stable.length, stablePoints,
    learnedCount: stats.learned.count, learnedPoints: stats.learned.points,
    partialCount: stats.partial.count, partialPoints: stats.partial.points,
    unlearnedCount: stats.unlearned.count, unlearnedPoints: stats.unlearned.points,
    unknownCount: stats.unknown.count, unknownPoints: stats.unknown.points,
  }
})
const typeChanges = computed(() => [
  { key: 'new', label: '新出现', rows: types.value.filter(t => t.tags.includes('new_in_newest')) },
  { key: 'absent', label: '未出现', rows: types.value.filter(t => t.tags.includes('absent_in_newest')) },
])

function displayName(name: string): string {
  return name.replace(/^\s*[\d☆]+(?:[.．]\d+)*[、.．]?\s*/, '').replace(/^题型[·：:]\s*/, '')
}
function cellOf(row: EntranceProfileReport['positions'][number], pid: number): EntranceCell | null {
  return row.cells[String(pid)] ?? null
}
function structureOf(pid: number, form: string) {
  return data.value?.structure[String(pid)]?.[form] ?? { count: 0, points: 0 }
}
function cellName(cell: EntranceCell): string {
  return displayName(cell.primary_type?.name || cell.sections[0]?.name || '题型待归类')
}
function typeRowFor(cell: EntranceCell): EntranceTypeRow | null {
  return cell.type_row_key ? typeByKey.value.get(cell.type_row_key) ?? null : null
}
function tagLabel(tag: string): string {
  const n = years.value.length, y = newestYear.value
  if (tag === 'all_years') return `${n} 年都出现`
  if (tag === 'fixed_position') return '题位固定'
  if (tag === 'high_points') return '高分值'
  if (tag === 'new_in_newest') return `${y} 新出现`
  if (tag === 'absent_in_newest') return `${y} 未出现`
  if (tag === 'difficulty_up') return '难度上升'
  return tag
}
function diffText(row: EntranceTypeRow): string {
  if (row.difficulty_min == null) return '待核对'
  if (row.difficulty_min === row.difficulty_max) return String(row.difficulty_min)
  return `${row.difficulty_min}–${row.difficulty_max}`
}
function sameTypeText(row: EntranceTypeRow): string {
  if (row.kind !== 'type' || !row.same_type_counts) return ''
  return `普通试卷 ${row.same_type_counts.ordinary} · 其他中考卷 ${row.same_type_counts.entrance}`
}
function pointsText(row: EntranceTypeRow): string {
  if (!multi.value) return `${row.total_points} 分`
  return usedAsc.value.map(p => row.points_by_year[String(p.year)] ?? '—').join(' / ')
}
function selectType(row: EntranceTypeRow, occ?: EntranceTypeOccurrence) {
  selected.value = { key: row.key, occ: occ ?? row.occurrences[0] ?? null }
  if (detailAnchor.value) detailAnchor.value.scrollTop = 0
}
function onSelectOccurrence(occ: EntranceTypeOccurrence) {
  if (selectedRow.value) selectType(selectedRow.value, occ)
}
function ensureSelection() {
  const rows = filteredTypes.value
  if (!rows.length) { selected.value = { key: null, occ: null }; return }
  const row = selected.value.key ? typeByKey.value.get(selected.value.key) : null
  if (!row) { selectType(rows[0]!); return }
  if (!selected.value.occ || !row.occurrences.some(o => o.question_id === selected.value.occ!.question_id)) {
    selected.value.occ = row.occurrences[0] ?? null
  }
}
function selectCell(cell: EntranceCell, paperId: number) {
  const row = typeRowFor(cell)
  if (!row) return
  selectType(row, row.occurrences.find(o => o.question_id === cell.question_id && o.paper_id === paperId) ?? row.occurrences[0])
}
const currentCell = computed(() => {
  const occ = selected.value.occ
  if (!occ) return null
  for (const row of data.value?.positions ?? []) {
    const cell = row.cells[String(occ.paper_id)]
    if (cell?.question_id === occ.question_id) return cell
  }
  return null
})
function sameAsPrev(row: EntranceProfileReport['positions'][number], index: number): boolean {
  const papers = usedAsc.value
  if (index <= 0) return false
  const prev = cellOf(row, papers[index - 1]!.id)
  const cur = cellOf(row, papers[index]!.id)
  return Boolean(prev?.type_key && cur?.type_key && prev.type_key === cur.type_key)
}
function changeText(row: EntranceProfileReport['positions'][number]): string {
  const papers = usedAsc.value
  if (papers.length < 2) return ''
  const a = cellOf(row, papers[papers.length - 2]!.id)
  const b = cellOf(row, papers[papers.length - 1]!.id)
  if (!a || !b) return ''
  if (a.type_key && b.type_key && a.type_key !== b.type_key) return '换题型'
  if (a.difficulty == null || b.difficulty == null) return '题型不变'
  const d = b.difficulty - a.difficulty
  return Math.abs(d) >= 0.8 ? `同题型 · 难度${d > 0 ? '↑' : '↓'}${Math.abs(d).toFixed(1)}` : '题型不变'
}
const paperDiffStats = computed(() => {
  const out = new Map<number, { avg: number | null; count: number; total: number; hard: number; hardest: EntranceCell | null }>()
  for (const paper of usedPapers.value) {
    const cells = (data.value?.positions ?? []).map(r => r.cells[String(paper.id)]).filter((c): c is EntranceCell => Boolean(c))
    const diffs = cells.map(c => c.difficulty).filter((d): d is number => d != null)
    const hardest = cells.filter(c => c.difficulty != null).sort((a, b) => (b.difficulty ?? 0) - (a.difficulty ?? 0))[0] ?? null
    out.set(paper.id, {
      avg: diffs.length ? diffs.reduce((s, d) => s + d, 0) / diffs.length : null,
      count: diffs.length,
      total: cells.length,
      hard: diffs.filter(d => d >= 7).length,
      hardest,
    })
  }
  return out
})
const volumeBars = computed(() => {
  const map = data.value?.volume_points_by_year ?? {}
  const vols = Object.keys(map).sort((a, b) => (volumeOrder.value.get(a) ?? 99) - (volumeOrder.value.get(b) ?? 99))
  return vols.map(id => ({ id, label: volumeName.value(id), years: map[id] ?? {} }))
})
function showTrendType(row: EntranceTypeRow) {
  selectType(row)
  revealDetail()
}
function showHardest(cell: EntranceCell, paperId: number) {
  selectCell(cell, paperId)
  revealDetail()
}
function revealDetail() {
  if (window.matchMedia('(max-width: 1199px)').matches) detailAnchor.value?.scrollIntoView({ block: 'start' })
}
const FORMS = ['选择', '填空', '解答'] as const
function percent(points: number, total: number): string {
  return total > 0 ? `${points / total * 100}%` : '0%'
}
function unassignedPoints(paper: EntranceProfileReport['reference']['used'][number]): number {
  return Math.max(0, paper.total_points - volumeBars.value.reduce((sum, v) => sum + (v.years[String(paper.year)] ?? 0), 0))
}
</script>

<template>
  <EntranceTrendReport v-if="trendsOpen" :profile="data" :initial-volume-id="scope.selectedVolumeId" @close="closeTrends" />
  <section v-show="!trendsOpen" class="entrance-profile" aria-label="中考考情">
    <header class="entrance-profile__top qb-browse-pane">
      <div class="entrance-profile__header">
        <div class="entrance-profile__controls">
          <p v-if="scopeText" class="entrance-profile__scope">学期范围 <strong>{{ scopeText }}</strong></p>
          <div v-if="strip && !error" class="entrance-filters qb-filter-line" role="group" aria-label="按当前学期筛选" @keydown="moveChoice($event, 'horizontal')">
            <button v-for="item in ([['all','全部'],['learned','已学'],['partial','含后续内容'],['unlearned','未学']] as const)" :key="item[0]"
              type="button" class="qb-filter-chip" :class="{ 'is-active': filter === item[0] }" :aria-pressed="filter === item[0]"
              @click="filter = item[0]">{{ item[1] }}</button>
          </div>
        </div>
        <div class="entrance-profile__actions">
          <AppButton size="small" @click="openTrends">
            <template #leading><TrendingUp :size="15" aria-hidden="true" /></template>
            三年趋势分析
          </AppButton>
          <AppButton :as="RouterLink" :to="{ query: { tab: 'paper' } }" variant="ghost" size="small">
            <template #leading><Star :size="15" aria-hidden="true" /></template>
            星标管理
          </AppButton>
        </div>
      </div>
      <div v-if="data" class="entrance-strip" role="group" aria-label="参照卷摘要">
        <div class="entrance-strip__reference">
          <span><strong>参照卷 {{ years.length }} 套</strong><template v-if="years.length"> · {{ years.join('、') }}</template></span>
          <PopoverRoot>
            <PopoverTrigger as-child>
              <AppButton variant="ghost" size="small">参照卷明细</AppButton>
            </PopoverTrigger>
            <PopoverPortal>
              <PopoverContent class="entrance-sources fx-popover" align="start" :side-offset="6" :collision-padding="12" aria-label="参照来源与统计口径" tabindex="0">
                <strong>参加分析</strong>
                <ul v-if="usedPapers.length">
                  <li v-for="paper in usedPapers" :key="paper.id">{{ paper.title }}<span> · {{ paper.year ?? '年份待核对' }}<template v-if="paper.is_recall"> · 回忆版</template></span></li>
                </ul>
                <p v-else>暂无参照卷。</p>
                <template v-if="data.reference.unused.length">
                  <strong>未纳入分析</strong>
                  <ul><li v-for="paper in data.reference.unused" :key="paper.id">{{ paper.title }}<span> · {{ paper.reason }}</span></li></ul>
                </template>
                <p v-if="data.gaps.missing_type || data.gaps.missing_knowledge || data.gaps.missing_difficulty || data.gaps.missing_points || data.gaps.pending_years" role="status">
                  <strong>资料待核对</strong>
                  {{ [data.gaps.missing_type ? `${data.gaps.missing_type} 题缺题型` : '', data.gaps.missing_knowledge ? `${data.gaps.missing_knowledge} 题缺直接知识` : '', data.gaps.missing_difficulty ? `${data.gaps.missing_difficulty} 题缺难度` : '', data.gaps.missing_points ? `${data.gaps.missing_points} 题分值待核对` : '', data.gaps.pending_years ? `${data.gaps.pending_years} 套年份待核对` : ''].filter(Boolean).join(' · ') }}
                </p>
                <strong>统计口径</strong>
                <ul>
                  <li>出现次数按套计。同一套卷里有多道同型题，只计一次出现。</li>
                  <li>题位按作答形式和题序对齐。同型题按主题型相同的题目记录计数。</li>
                </ul>
              </PopoverContent>
            </PopoverPortal>
          </PopoverRoot>
        </div>
        <template v-if="strip && !error">
          <p class="entrance-strip__latest">
            <strong>{{ strip.newest.year }} 年卷</strong>
            <span>已学 {{ strip.learnedCount }} 题 {{ strip.learnedPoints }} 分</span>
            <span>含后续内容 {{ strip.partialCount }} 题 {{ strip.partialPoints }} 分</span>
            <span>未学 {{ strip.unlearnedCount }} 题 {{ strip.unlearnedPoints }} 分</span>
            <span v-if="strip.unknownCount">待核对 {{ strip.unknownCount }} 题 {{ strip.unknownPoints }} 分</span>
          </p>
          <p v-if="multi"><strong>{{ years.length }} 年都出现的题型</strong> {{ strip.stableCount }} 个 · {{ newestYear }} 年卷占 {{ strip.stablePoints }} 分</p>
        </template>
      </div>
    </header>
    <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="选择学期后，可对照教学进度查看中考题型。">
      <template #actions><AppButton @click="examPicker = true">选择教学学期</AppButton></template>
    </StatePanel>
    <StatePanel v-else-if="loading && !data" kind="loading" title="正在读取中考考情" />
    <StatePanel v-else-if="error" kind="error" :title="error" retry-label="重试" @retry="load" />
    <StatePanel v-else-if="!usedPapers.length" kind="empty" title="先星标深圳中考真题卷" description="在试卷目录中点亮卷名前的星标。考情统计需要一套年份已知的参照卷，趋势分析至少需要两个年份。">
      <template #actions><AppButton variant="secondary" :as="RouterLink" :to="{ query: { tab: 'paper' } }">去试卷目录</AppButton></template>
    </StatePanel>
    <template v-else-if="data && strip">
      <div class="entrance-profile__layout">
        <div>
          <section class="entrance-block">
            <header class="entrance-heading">
              <h3>重点题型</h3>
              <AppHelpTooltip label="重点题型排序">
                <template v-if="multi">
                  <p>先按出现套数排序，再按年份权重和平均分值排序。越近的年份权重越高。</p>
                  <p>分值从早到晚按年排列。同型题从左到右为普通试卷和其他中考卷的题数。</p>
                </template>
                <p v-else>一套卷按题型总分排序。</p>
              </AppHelpTooltip>
            </header>
            <StatePanel v-if="!shownTypes.length" compact kind="empty" :title="filter === 'all' ? '当前没有可统计的题型' : '没有符合当前学期筛选的题型'">
              <template v-if="filter !== 'all'" #actions><AppButton size="small" variant="secondary" @click="filter = 'all'">查看全部题型</AppButton></template>
            </StatePanel>
            <div v-else class="entrance-table-wrap">
              <table class="entrance-table">
                <thead><tr><th scope="col" class="app-choice-heading">题型</th><th scope="col">出现</th><th scope="col">题位</th><th scope="col">分值</th><th scope="col">难度</th><th scope="col">{{ volumeLabel }}</th><th scope="col" aria-label="同型题，普通试卷和其他中考卷">同型题<small>普通 / 其他中考</small></th></tr></thead>
                <TransitionGroup name="fx-disclosure" tag="tbody" id="entrance-type-rows">
                  <tr v-for="row in shownTypes" :key="row.key" class="entrance-row fx-disclosure-row app-choice-mark" :aria-current="selected.key === row.key" @click="selectType(row)">
                    <td><div class="fx-disclosure-cell">
                      <button type="button" class="entrance-type-name app-text-action" :aria-pressed="selected.key === row.key" @click.stop="selectType(row)">{{ displayName(row.name) }}</button>
                      <div v-if="row.type_pending || row.tags.length" class="entrance-type-tags">
                        <span v-if="row.type_pending" class="entrance-tag is-gone">题型待归类</span>
                        <span v-for="tag in row.tags" :key="tag" class="entrance-tag" :class="{ 'is-hot': tag === 'all_years' || tag === 'high_points', 'is-new': tag === 'new_in_newest', 'is-gone': tag === 'absent_in_newest' }">{{ tagLabel(tag) }}</span>
                      </div>
                    </div></td>
                    <td :title="multi ? `出现于 ${row.years.join('、')} 年` : undefined"><div class="fx-disclosure-cell">{{ multi ? `${row.years.length}/${years.length} 年` : '本卷' }}</div></td>
                    <td><div class="fx-disclosure-cell">{{ row.positions.join('、') }}</div></td>
                    <td><div class="fx-disclosure-cell">{{ pointsText(row) }}</div></td>
                    <td><div class="fx-disclosure-cell">{{ diffText(row) }}</div></td>
                    <td><div class="fx-disclosure-cell"><span class="entrance-state" :class="STATE_CLASS[row.learned]">{{ STATE_TEXT[row.learned] }}</span></div></td>
                    <td :title="sameTypeText(row) || undefined"><div class="fx-disclosure-cell">{{ row.kind === 'type' && row.same_type_counts ? `${row.same_type_counts.ordinary} / ${row.same_type_counts.entrance}` : '—' }}</div></td>
                  </tr>
                </TransitionGroup>
              </table>
            </div>
            <AppButton v-if="filteredTypes.length > 10" variant="disclosure" size="small" class="entrance-more" :aria-expanded="showAll"
              aria-controls="entrance-type-rows" @click="showAll = !showAll">{{ showAll ? '收起题型' : `展开全部 ${filteredTypes.length} 个题型` }}</AppButton>
          </section>
          <section class="entrance-block">
            <header class="entrance-heading">
              <h3>卷面地图</h3>
              <span><template v-if="multi">↔ 与上年同题位、同题型。 </template>淡色题位在筛选范围外。</span>
            </header>
            <div class="entrance-table-wrap">
              <table class="entrance-table entrance-map">
                <thead><tr><th scope="col">题位</th><th v-for="paper in usedAsc" :key="paper.id" scope="col">{{ paper.year }}</th><th v-if="multi" scope="col" class="entrance-map__chg">最近变化</th></tr></thead>
                <tbody>
                  <tr v-for="row in data.positions" :key="row.key">
                    <th scope="row">{{ row.label }}</th>
                    <td v-for="(paper, i) in usedAsc" :key="paper.id" class="entrance-map__cell">
                      <button v-if="cellOf(row, paper.id)" type="button" class="entrance-cellbtn"
                        :class="[STATE_CLASS[cellOf(row, paper.id)!.learned], { 'is-dim': filter !== 'all' && cellOf(row, paper.id)!.learned !== filter }]"
                        :aria-pressed="selected.occ ? selected.occ.question_id === cellOf(row, paper.id)!.question_id : selectedRow != null && cellOf(row, paper.id)!.type_row_key === selectedRow.key"
                        @click="selectCell(cellOf(row, paper.id)!, paper.id)">
                        <span><template v-if="sameAsPrev(row, i)"><span class="entrance-same" aria-hidden="true">↔ </span><span class="sr-only">与前一年同题位、同题型。 </span></template>{{ cellName(cellOf(row, paper.id)!) }}</span>
                        <small>{{ cellOf(row, paper.id)!.points ?? '?' }} 分 · 难度 {{ cellOf(row, paper.id)!.difficulty ?? '待核对' }} · {{ STATE_TEXT[cellOf(row, paper.id)!.learned] }}</small>
                      </button>
                    </td>
                    <td v-if="multi" class="entrance-map__chg">{{ changeText(row) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
          <section class="entrance-block entrance-trends" aria-labelledby="entrance-trend-title">
            <header class="entrance-heading">
              <h3 id="entrance-trend-title">历年对比</h3><span>整卷统计</span>
            </header>
            <div class="entrance-trend-grid">
              <section class="entrance-trend-section entrance-difficulty" aria-labelledby="entrance-difficulty-title">
                <header class="entrance-heading">
                  <h4 id="entrance-difficulty-title">平均难度</h4>
                  <AppHelpTooltip label="平均难度口径">
                    <p>难度为 1–10，数值越大越难。有效难度按整题等权平均。</p>
                    <p>「难度 ≥ 7」只统计有有效难度的题目。</p>
                  </AppHelpTooltip>
                </header>
                <div class="entrance-difficulty-axis" aria-hidden="true"><span>1</span><span>4</span><span>7</span><span>10</span></div>
                <div v-for="paper in usedAsc" :key="paper.id" class="entrance-difficulty-row">
                  <div class="entrance-difficulty-main">
                    <strong>{{ paper.year }}</strong>
                    <div class="entrance-difficulty-track" aria-hidden="true">
                      <span v-if="paperDiffStats.get(paper.id)?.avg != null" class="entrance-difficulty-fill" :style="{ width: `${(paperDiffStats.get(paper.id)!.avg! - 1) / 9 * 100}%` }" />
                      <span v-if="paperDiffStats.get(paper.id)?.avg != null" class="entrance-difficulty-dot" :style="{ left: `${(paperDiffStats.get(paper.id)!.avg! - 1) / 9 * 100}%` }" />
                    </div>
                    <b class="entrance-average">{{ paperDiffStats.get(paper.id)?.avg?.toFixed(1) ?? '—' }}</b>
                  </div>
                  <div class="entrance-difficulty-meta">
                    <span>纳入 {{ paperDiffStats.get(paper.id)?.count ?? 0 }}/{{ paperDiffStats.get(paper.id)?.total ?? 0 }} 题</span>
                    <span>难度 ≥ 7 有 {{ paperDiffStats.get(paper.id)?.hard ?? 0 }} 题</span>
                    <AppButton v-if="paperDiffStats.get(paper.id)?.hardest" variant="ghost" size="small"
                      :disabled="!typeRowFor(paperDiffStats.get(paper.id)!.hardest!)" @click="showHardest(paperDiffStats.get(paper.id)!.hardest!, paper.id)">
                      最难 · {{ paperDiffStats.get(paper.id)!.hardest!.position }} · {{ paperDiffStats.get(paper.id)!.hardest!.difficulty }}
                    </AppButton>
                    <span v-else>难度待核对</span>
                  </div>
                </div>
              </section>
              <section class="entrance-trend-section entrance-structure" aria-label="卷面结构">
                <header class="entrance-heading"><h4>卷面结构</h4></header>
                <div v-for="paper in usedAsc" :key="paper.id" class="entrance-structure-row">
                  <div class="entrance-chart-row-head"><strong>{{ paper.year }}</strong><span>{{ paper.question_count }} 题 · 已知 {{ paper.total_points }} 分</span></div>
                  <div class="entrance-stack entrance-structure-stack" :aria-label="`${paper.year} 卷面分值结构`">
                    <span v-for="(form, i) in FORMS" :key="form" :class="`is-form-${i}`" :style="{ flex: structureOf(paper.id, form).points }" :title="`${form} ${structureOf(paper.id, form).count} 题 / ${structureOf(paper.id, form).points} 分`">
                      <template v-if="structureOf(paper.id, form).points">{{ structureOf(paper.id, form).points }}</template>
                    </span>
                  </div>
                  <p class="entrance-structure-counts"><span v-for="(form, i) in FORMS" :key="form"><i :class="`is-form-${i}`" />{{ form }} {{ structureOf(paper.id, form).count }} 题</span></p>
                </div>
                <p v-if="data.gaps.missing_points" class="entrance-chart-note">{{ data.gaps.missing_points }} 道题分值待核对。</p>
              </section>
              <section class="entrance-trend-section entrance-volume-section" aria-label="各册分值">
                <header class="entrance-heading">
                  <h4>各册分值</h4>
                  <AppHelpTooltip label="各册分值口径"><p>以题目主要小节确定册别。条长表示该册分值占本卷已知总分的比例。</p></AppHelpTooltip>
                </header>
                <div v-for="paper in usedAsc" :key="paper.id" class="entrance-volume-row">
                  <strong>{{ paper.year }}</strong>
                  <div class="entrance-stack entrance-volume-stack" :aria-label="`${paper.year} 各册分值`">
                    <template v-for="v in volumeBars" :key="v.id">
                      <span v-if="v.years[String(paper.year)]" :style="{ width: percent(v.years[String(paper.year)]!, paper.total_points), background: volumeColor(v.id) }" :title="`${v.label} ${v.years[String(paper.year)]} 分`" />
                    </template>
                    <span v-if="unassignedPoints(paper)" class="is-unassigned" :style="{ width: percent(unassignedPoints(paper), paper.total_points) }" :title="`册别待核对 ${unassignedPoints(paper)} 分`" />
                  </div>
                  <span>{{ paper.total_points }} 分</span>
                </div>
                <table class="entrance-volume-values">
                  <thead><tr><th scope="col">册别</th><th v-for="paper in usedAsc" :key="paper.id" scope="col">{{ paper.year }}</th></tr></thead>
                  <tbody>
                    <tr v-for="v in volumeBars" :key="v.id"><th scope="row"><i :style="{ background: volumeColor(v.id) }" />{{ v.label }}</th><td v-for="paper in usedAsc" :key="paper.id">{{ v.years[String(paper.year)] ?? 0 }} 分</td></tr>
                    <tr v-if="usedAsc.some(p => unassignedPoints(p) > 0)"><th scope="row">册别待核对</th><td v-for="paper in usedAsc" :key="paper.id">{{ unassignedPoints(paper) }} 分</td></tr>
                  </tbody>
                </table>
              </section>
              <section class="entrance-trend-section entrance-changes" aria-labelledby="entrance-changes-title">
                <header class="entrance-heading">
                  <h4 id="entrance-changes-title">{{ newestYear }} 年题型变化</h4>
                  <span v-if="multi">对比 {{ years.slice(0, -1).join('、') }} 年</span>
                  <span v-if="multi">● 出现　— 未出现</span>
                </header>
                <div v-if="multi" class="entrance-change-groups" :style="{ '--entrance-year-count': years.length }">
                  <section v-for="group in typeChanges" :key="group.key" class="entrance-change-group" :class="`is-${group.key}`" :aria-label="group.label">
                    <h5>{{ group.label }} <span>{{ group.rows.length }} 个题型</span></h5>
                    <div v-if="group.rows.length" class="entrance-change-axis app-choice-heading" aria-hidden="true"><span>题型</span><span v-for="year in years" :key="year">{{ year }}</span></div>
                    <TransitionGroup name="fx-disclosure" tag="ul" :id="`entrance-${group.key}-types`">
                      <li v-for="row in expandedChanges[group.key] ? group.rows : group.rows.slice(0, 6)" :key="row.key">
                        <button type="button" class="entrance-change-item app-choice-mark" :aria-pressed="selected.key === row.key" @click="showTrendType(row)">
                          <span class="app-action-label">{{ displayName(row.name) }}</span>
                          <span v-for="year in years" :key="year" class="entrance-change-presence" :aria-label="`${year} 年${row.years.includes(year) ? '出现' : '未出现'}`"><i v-if="row.years.includes(year)" aria-hidden="true" /><span v-else aria-hidden="true">—</span></span>
                        </button>
                      </li>
                    </TransitionGroup>
                    <AppButton v-if="group.rows.length > 6" variant="disclosure" size="small" class="entrance-more"
                      :aria-expanded="Boolean(expandedChanges[group.key])" :aria-controls="`entrance-${group.key}-types`"
                      @click="expandedChanges[group.key] = !expandedChanges[group.key]">{{ expandedChanges[group.key] ? '收起题型' : `展开全部 ${group.rows.length} 个题型` }}</AppButton>
                  </section>
                </div>
                <p v-else class="entrance-note">再星标一套年份已知的往年深圳中考卷，即可比较题型变化。</p>
              </section>
            </div>
          </section>
        </div>
        <div ref="detailAnchor" v-content-change="selected.occ?.question_id ?? selected.key" class="entrance-profile__detail"><EntranceQuestionDetail :row="selectedRow" :occurrence="selected.occ" :cell="currentCell"
          :volumes="catalog" :selected-order="selectedOrder" :newest-year="newestYear" :year-count="years.length"
          @select="onSelectOccurrence" /></div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.entrance-profile { flex: 1; min-height: 0; overflow: auto; }
.entrance-profile__layout > div { min-width: 0; }
.entrance-profile__detail {
  padding: var(--space-4);
  scroll-margin-block-start: var(--space-3);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
}
.entrance-profile__top { margin-block-end: var(--space-3); }
.entrance-profile__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2) var(--space-4);
  padding: var(--space-2) var(--space-4);
}
.entrance-profile__controls, .entrance-profile__actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.entrance-profile__controls { column-gap: var(--space-4); }
.entrance-profile__scope { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.entrance-profile__scope strong { color: var(--color-text-primary); font-weight: var(--font-weight-medium); }
.entrance-filters .qb-filter-chip { min-height: var(--control-height-small); padding: var(--space-1) var(--space-3); font-size: var(--font-size-dense); }
.entrance-filters .qb-filter-chip:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.entrance-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-5);
  padding: var(--space-1) var(--space-4);
  border-block-start: 1px solid var(--color-border-subtle);
  background: var(--color-bg-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-dense);
  font-variant-numeric: tabular-nums;
}
.entrance-strip p { margin: 0; }
.entrance-strip strong { color: var(--color-text-primary); font-weight: var(--font-weight-semibold); }
.entrance-strip__reference { display: flex; align-items: center; gap: var(--space-1); }
.entrance-strip__latest { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); }
.entrance-strip__latest span { white-space: nowrap; }
:global(.entrance-sources) {
  z-index: 80;
  width: min(460px, calc(100vw - 24px));
  max-height: min(60vh, var(--reka-popover-content-available-height));
  overflow-y: auto;
  overflow-wrap: anywhere;
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  box-shadow: var(--shadow-overlay);
  font-size: var(--font-size-dense);
  line-height: var(--line-height-body);
}
:global(.entrance-sources strong) { display: block; color: var(--color-text-primary); }
:global(.entrance-sources ul), :global(.entrance-sources p) { margin: var(--space-1) 0 var(--space-3); }
:global(.entrance-sources ul) { padding-inline-start: var(--space-4); list-style: disc; }
:global(.entrance-sources ul:last-child) { margin-block-end: 0; }
:global(.entrance-sources li + li) { margin-block-start: var(--space-1); }
:global(.entrance-sources li span) { color: var(--color-text-secondary); }
.entrance-block { background: var(--color-bg-surface); border: 1px solid var(--color-border-default); border-radius: var(--radius-panel); padding: var(--space-3) var(--space-4); margin-bottom: var(--space-3); }
.entrance-heading { display: flex; flex-wrap: wrap; align-items: center; min-height: var(--control-height-default); column-gap: var(--space-2); margin-block-end: var(--space-2); }
.entrance-heading :is(h3, h4) { margin: 0; font-weight: var(--font-weight-semibold); line-height: var(--line-height-tight); }
.entrance-heading h3 { font-size: var(--font-size-h3); }
.entrance-heading h4 { font-size: var(--font-size-body); }
.entrance-heading > span:not(.app-help-tooltip) { color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.entrance-table-wrap { overflow-x: auto; }
.entrance-table { border-collapse: collapse; width: 100%; font-size: var(--font-size-dense); font-variant-numeric: tabular-nums; }
.entrance-table th, .entrance-table td { border-bottom: 1px solid var(--color-border-subtle); padding: var(--space-2); text-align: left; vertical-align: middle; }
.entrance-table tr > * + * { border-inline-start: 1px solid var(--color-border-subtle); }
.entrance-table thead th { padding-block: 6px; background: var(--color-bg-subtle); color: var(--color-text-primary); font-weight: var(--font-weight-semibold); line-height: var(--line-height-tight); white-space: nowrap; }
.entrance-table th small { display: block; font-size: var(--font-size-caption); font-weight: var(--font-weight-regular); color: var(--color-text-secondary); }
.entrance-table:not(.entrance-map) :is(th, td):is(:nth-child(2), :nth-child(4), :nth-child(5), :last-child) { text-align: right; }
.entrance-row { cursor: pointer; }
.entrance-row td { padding: 0; }
.entrance-row .fx-disclosure-cell { padding: var(--space-2); }
.entrance-row td:first-child > .fx-disclosure-cell { padding-block: var(--space-1); padding-inline-start: 0; }
.entrance-row td:not(:first-child):not(:nth-child(3)) { white-space: nowrap; }
.entrance-row:hover { background: var(--color-bg-subtle); }
.entrance-type-name { display: inline; min-height: 24px; border: 0; font-weight: var(--font-weight-medium); line-height: var(--line-height-tight); text-align: left; overflow-wrap: anywhere; }
.entrance-type-tags { display: flex; flex-wrap: wrap; gap: var(--space-1); margin-block-start: 2px; }
.entrance-type-name:focus-visible, .entrance-cellbtn:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.entrance-tag { padding: 1px 6px; border-radius: var(--radius-control); font-size: var(--font-size-caption); background: var(--color-info-subtle); color: var(--color-info); white-space: nowrap; }
.entrance-tag.is-hot { background: var(--color-danger-subtle); color: var(--color-danger); }
.entrance-tag.is-new { background: var(--color-accent-subtle); color: var(--color-accent); }
.entrance-tag.is-gone { background: var(--color-bg-subtle); color: var(--color-text-secondary); }
.entrance-state { display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: var(--font-size-caption); white-space: nowrap; }
.entrance-state.is-learned { background: var(--color-success-subtle); color: var(--color-success); }
.entrance-state.is-partial { background: var(--color-warning-subtle); color: var(--color-warning); }
.entrance-state.is-unlearned { background: var(--color-bg-subtle); color: var(--color-text-secondary); }
.entrance-more { margin-block-start: var(--space-2); }
.entrance-map { table-layout: fixed; }
.entrance-map thead th:first-child { width: 6.5em; }
.entrance-map tbody th { font-weight: var(--font-weight-medium); white-space: nowrap; }
.entrance-map td.entrance-map__cell { padding: var(--space-1); }
.entrance-cellbtn {
  display: grid;
  align-content: center;
  gap: 2px;
  width: 100%;
  min-height: var(--control-height-default);
  padding: 6px var(--space-3);
  border: 1px solid var(--color-border-default);
  border-left-width: 4px;
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  cursor: pointer;
  font: inherit;
  line-height: var(--line-height-tight);
  text-align: left;
  overflow-wrap: anywhere;
}
.entrance-cellbtn.is-learned { border-left-color: var(--color-success); }
.entrance-cellbtn.is-partial { border-left-color: var(--color-warning-mark); }
.entrance-cellbtn.is-unlearned { border-left-color: var(--color-border-strong); }
.entrance-cellbtn.is-dim { border-color: var(--color-border-subtle); background: var(--color-bg-subtle); color: var(--color-text-secondary); }
.entrance-cellbtn:hover, .entrance-cellbtn[aria-pressed='true'] { background: var(--color-accent-subtle); }
.entrance-cellbtn[aria-pressed='true'] { box-shadow: inset 0 0 0 1px var(--color-accent); }
.entrance-cellbtn > span { text-wrap: pretty; }
.entrance-cellbtn small { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.entrance-same { color: var(--color-accent); font-weight: var(--font-weight-semibold); }
.entrance-map__chg { width: 10em; font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.entrance-trends { container: entrance-trends / inline-size; }
.entrance-trend-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: var(--space-6); }
.entrance-trend-section { min-width: 0; padding-bottom: var(--space-4); font-size: var(--font-size-dense); font-variant-numeric: tabular-nums; }
.entrance-chart-note { margin: var(--space-2) 0 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.entrance-difficulty-axis { display: flex; justify-content: space-between; margin: 0 54px 0 68px; color: var(--color-text-secondary); }
.entrance-difficulty-row { padding: var(--space-2) 0; border-bottom: 1px solid var(--color-border-subtle); }
.entrance-difficulty-main { display: grid; grid-template-columns: 56px minmax(0, 1fr) 42px; align-items: center; gap: 12px; }
.entrance-difficulty-main > strong { font-size: var(--font-size-dense); }
.entrance-difficulty-track { position: relative; height: 10px; background: var(--color-bg-subtle); border-radius: 3px; }
.entrance-difficulty-fill { display: block; height: 100%; border-radius: inherit; background: var(--color-accent); }
.entrance-difficulty-dot { position: absolute; top: 50%; width: 14px; height: 14px; border: 2px solid var(--color-bg-surface); border-radius: 50%; background: var(--color-accent); transform: translate(-50%, -50%); }
.entrance-average { text-align: right; font-size: var(--font-size-h2); line-height: 1.2; }
.entrance-difficulty-meta { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-1) var(--space-2); margin-block-start: var(--space-1); color: var(--color-text-secondary); }
.entrance-difficulty-meta > span { white-space: nowrap; }
.entrance-chart-row-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: var(--space-2); margin-bottom: var(--space-2); }
.entrance-chart-row-head > strong { font-size: var(--font-size-dense); }
.entrance-chart-row-head > span { color: var(--color-text-secondary); }
.entrance-structure-row { padding: var(--space-2) 0; border-bottom: 1px solid var(--color-border-subtle); }
.entrance-stack { display: flex; overflow: hidden; border-radius: 4px; background: var(--color-bg-subtle); }
.entrance-stack > span { height: 100%; min-width: 0; }
.entrance-structure-stack { height: 32px; }
.entrance-structure-stack > span { display: flex; align-items: center; justify-content: center; color: var(--color-bg-surface); font-weight: 600; }
.entrance-structure-stack > span + span { border-left: 2px solid var(--color-bg-surface); }
.entrance-structure-stack .is-form-0 { color: var(--color-text-primary); }
.is-form-0 { background: var(--color-chart-soft); }
.is-form-1 { background: var(--color-chart-strong); }
.is-form-2 { background: var(--color-accent); }
.entrance-structure-counts { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); margin: var(--space-2) 0 0; color: var(--color-text-secondary); }
.entrance-structure-counts > span { display: inline-flex; align-items: center; gap: 5px; }
.entrance-structure-counts i, .entrance-volume-values i { display: inline-block; flex-shrink: 0; width: 10px; height: 10px; border-radius: 2px; }
.entrance-volume-section, .entrance-changes { grid-column: 1 / -1; border-top: 1px solid var(--color-border-default); padding-top: var(--space-3); }
.entrance-volume-row { display: grid; grid-template-columns: 56px minmax(0, 1fr) 64px; gap: 12px; align-items: center; margin-bottom: 12px; }
.entrance-volume-row > span { text-align: right; color: var(--color-text-secondary); }
.entrance-volume-stack { height: 26px; }
.entrance-volume-stack > span { flex-shrink: 0; border-right: 2px solid var(--color-bg-surface); }
.entrance-volume-stack > span:last-child { border-right: 0; }
.entrance-volume-stack .is-unassigned { background: var(--color-border-strong); }
.entrance-volume-values { border-collapse: collapse; width: 100%; margin-top: var(--space-3); }
.entrance-volume-values th, .entrance-volume-values td { border-bottom: 1px solid var(--color-border-subtle); padding: 7px 10px; text-align: right; }
.entrance-volume-values th:first-child { text-align: left; }
.entrance-volume-values thead { color: var(--color-text-secondary); }
.entrance-volume-values tbody th { font-weight: 500; }
.entrance-volume-values i { margin-right: 8px; }
.entrance-changes { padding-bottom: 0; }
.entrance-change-groups { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-4) var(--space-6); }
.entrance-change-group { min-width: 0; }
.entrance-change-group h5 { margin: 0 0 var(--space-2); font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); }
.entrance-change-group h5 span { margin-inline-start: var(--space-1); color: var(--color-text-secondary); font-weight: var(--font-weight-regular); }
.entrance-change-group.is-new h5 { color: var(--color-accent); }
.entrance-change-group ul { list-style: none; margin: 0; padding: 0; }
.entrance-change-axis, .entrance-change-item { display: grid; grid-template-columns: minmax(0, 1fr) repeat(var(--entrance-year-count), 4ch); align-items: center; gap: var(--space-2); padding-inline: var(--space-3); }
.entrance-change-axis { padding-block-end: var(--space-2); color: var(--color-text-secondary); }
.entrance-change-axis > span:not(:first-child) { text-align: center; }
.entrance-change-item { width: 100%; min-height: var(--control-height-large); padding-block: var(--space-2); border: 0; border-top: 1px solid var(--color-border-subtle); background: none; color: var(--color-text-primary); font: inherit; line-height: var(--line-height-tight); text-align: left; cursor: pointer; }
.entrance-change-item > span:first-child { overflow-wrap: anywhere; }
.entrance-change-item:hover { background: var(--color-bg-subtle); }
.entrance-change-item[aria-pressed="true"] { background: var(--color-accent-subtle); }
.entrance-change-presence { display: flex; justify-content: center; color: var(--color-text-muted); }
.entrance-change-presence i { width: 9px; height: 9px; border-radius: 50%; background: var(--color-accent); }
.entrance-change-item:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
@container entrance-trends (max-width: 760px) {
  .entrance-trend-grid, .entrance-change-groups { grid-template-columns: minmax(0, 1fr); }
  .entrance-structure { border-top: 1px solid var(--color-border-default); padding-top: var(--space-3); }
}
.entrance-note { margin: 0; color: var(--color-text-secondary); }
@media (min-width: 1200px) {
  .entrance-profile { container-type: size; }
  .entrance-profile__layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 400px); gap: var(--space-4); align-items: start; }
  .entrance-profile__detail { position: sticky; top: var(--space-1); max-height: calc(100cqh - var(--space-2)); overflow: auto; scrollbar-gutter: stable; }
}
@media (max-width: 650px) {
  .entrance-block { padding-inline: var(--space-3); }
  .entrance-map { min-width: 480px; }
}
</style>
