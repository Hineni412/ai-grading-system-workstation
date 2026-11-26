<script setup lang="ts">
import { CircleHelp, Star, TrendingUp } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { type EntranceCell, type EntranceProfileReport, type EntranceTypeOccurrence, type EntranceTypeRow, type EntranceLearnedState } from '../../api/question-bank'
import { useQuestionBankStore } from '../../stores/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import EntranceQuestionDetail from './EntranceQuestionDetail.vue'

const EntranceTrendReport = defineAsyncComponent(() => import('./EntranceTrendReport.vue'))
const trendsOpen = ref(false)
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
const scopeText = computed(() => data.value?.scope.map(volume => volume.label).join('、') ?? '')
const VOLUME_COLORS = ['var(--color-chart-soft)', 'var(--color-chart-medium)', 'var(--color-chart-strong)', 'var(--color-ai)', 'var(--color-warning)', 'var(--color-danger)', 'var(--color-info)']
const catalog = computed(() => scope.volumes)
const volumeColor = computed(() => {
  const order = new Map(catalog.value.map((v, i) => [v.id, i]))
  return (id: string) => VOLUME_COLORS[(order.get(id) ?? 0) % VOLUME_COLORS.length]
})
const volumeName = computed(() => {
  const map = new Map(catalog.value.map(v => [v.id, `${v.grade.replace('年级', '')}${v.semester.startsWith('上') ? '上' : v.semester.startsWith('下') ? '下' : ''}`]))
  return (id: string) => map.get(id) ?? id
})
const volumeOrder = computed(() => new Map(catalog.value.map(v => [v.id, v.order])))
const selectedOrder = computed(() => scope.selectedVolume?.order ?? null)

const filteredTypes = computed(() => filter.value === 'all' ? types.value : types.value.filter(t => t.learned === filter.value))
const shownTypes = computed(() => showAll.value ? filteredTypes.value : filteredTypes.value.slice(0, 10))
const selectedRow = computed(() => selected.value.key ? typeByKey.value.get(selected.value.key) ?? null : null)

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
  { key: 'new', label: '新出现', description: '本年出现，此前参照卷未出现', rows: types.value.filter(t => t.tags.includes('new_in_newest')) },
  { key: 'absent', label: '未出现', description: '此前参照卷出现，本年未出现', rows: types.value.filter(t => t.tags.includes('absent_in_newest')) },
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
  if (row.kind !== 'type' || !row.same_type_counts) return '—'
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
  const rows = types.value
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
  return `题型不变${Math.abs(d) >= 0.8 ? ` · 难度 ${d > 0 ? '↑' : '↓'}${Math.abs(d).toFixed(1)}` : ''}`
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
function onRowKeydown(event: KeyboardEvent, row: EntranceTypeRow) {
  if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectType(row) }
}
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
        <h2>中考考情</h2>
        <p v-if="scopeText" class="entrance-profile__scope">学期范围 {{ scopeText }}</p>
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
              <AppIconButton label="参照来源与统计口径" size="compact"><CircleHelp :size="16" aria-hidden="true" /></AppIconButton>
            </PopoverTrigger>
            <PopoverPortal>
              <PopoverContent class="entrance-sources fx-popover" align="start" :side-offset="6" :collision-padding="12" aria-label="参照来源与统计口径" tabindex="0">
                <strong>参照来源与统计口径</strong>
                <p>参加分析：{{ usedPapers.map(p => `${p.title}（${p.year ?? '年份待核对'}${p.is_recall ? '·回忆版' : ''}）`).join('、') || '无' }}</p>
                <p v-if="data.reference.unused.length">未纳入：{{ data.reference.unused.map(p => `${p.title}（${p.reason}）`).join('、') }}</p>
                <p v-if="data.gaps.missing_type || data.gaps.missing_knowledge || data.gaps.missing_difficulty || data.gaps.missing_points || data.gaps.pending_years" role="status">
                  资料缺口：{{ [data.gaps.missing_type ? `${data.gaps.missing_type} 题缺题型` : '', data.gaps.missing_knowledge ? `${data.gaps.missing_knowledge} 题缺直接知识` : '', data.gaps.missing_difficulty ? `${data.gaps.missing_difficulty} 题缺难度` : '', data.gaps.missing_points ? `${data.gaps.missing_points} 题分值待核对` : '', data.gaps.pending_years ? `${data.gaps.pending_years} 套年份待核对` : ''].filter(Boolean).join('；') }}
                </p>
                <p>出现＝该题型在几套卷中出现，同卷多题计一次；题位按作答形式与题序对齐；同型题＝主题型相同的题，按题目记录计数；年份权重只用于同出现次数的排序；一套卷时写“本卷出现”，多套写“N 年都出现”，不使用“必考”“趋势确定”。</p>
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
          <p v-if="multi"><strong>{{ years.length }} 年都出现</strong> {{ strip.stableCount }} 个题型 · 占 {{ newestYear }} 年卷 {{ strip.stablePoints }} 分</p>
        </template>
      </div>
    </header>
    <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="在左侧当前考试中选择学期，查看累计学期范围内的中考考情。" />
    <StatePanel v-else-if="loading && !data" kind="loading" title="正在读取中考考情" />
    <StatePanel v-else-if="error" kind="error" :title="error" retry-label="重试" @retry="load" />
    <StatePanel v-else-if="!usedPapers.length" kind="empty" title="先星标深圳中考真题卷" description="去重后取最近 3 个年份已知的套卷参加分析。其余星标卷及未纳入原因可在参照卷旁查看。" />
    <template v-else-if="data && strip">
      <div class="entrance-filters qb-filter-line" role="group" aria-label="按当前学期筛选">
        <button v-for="item in ([['all','全部'],['learned','只看已学'],['partial','只看含后续内容'],['unlearned','只看未学']] as const)" :key="item[0]" type="button" class="qb-filter-chip" :class="{ 'is-active': filter === item[0] }" :aria-pressed="filter === item[0]" @click="filter = item[0]">{{ item[1] }}</button>
      </div>
      <div class="entrance-profile__layout">
        <div>
          <section class="entrance-block">
            <h3>重点题型</h3>
            <p class="entrance-profile__meta">{{ multi ? '按出现年数排序；出现年数相同时，越近的年份越靠前，再按分值。点一行在右侧看题和同型题。' : '只有 1 套卷：按分值排序。再星标往年卷后，按出现年数排序并标出变化。' }}</p>
            <table class="entrance-table">
              <thead><tr><th>题型</th><th>出现</th><th>题位</th><th>分值</th><th>难度</th><th>{{ volumeLabel }}</th><th>同型题</th></tr></thead>
              <tbody>
                <tr v-for="row in shownTypes" :key="row.key" class="entrance-row" :class="{ 'is-sel': selected.key === row.key }" tabindex="0" @click="selectType(row)" @keydown="onRowKeydown($event, row)">
                  <td><div>{{ displayName(row.name) }}</div><span v-if="row.type_pending" class="entrance-tag is-gone">题型待归类</span><span v-for="tag in row.tags" :key="tag" class="entrance-tag" :class="{ 'is-hot': tag === 'all_years' || tag === 'high_points', 'is-new': tag === 'new_in_newest', 'is-gone': tag === 'absent_in_newest' }">{{ tagLabel(tag) }}</span></td>
                  <td><span class="entrance-dots"><i v-for="paper in usedAsc" :key="paper.id" :class="{ 'is-on': row.years.includes(paper.year!) }" :title="String(paper.year)" /></span> {{ multi ? `${row.years.length}/${years.length} 年` : '本卷' }}</td>
                  <td>{{ row.positions.join('、') }}</td>
                  <td>{{ pointsText(row) }}</td>
                  <td>{{ diffText(row) }}</td>
                  <td><span class="entrance-state" :class="STATE_CLASS[row.learned]">{{ STATE_TEXT[row.learned] }}</span></td>
                  <td>{{ sameTypeText(row) }}</td>
                </tr>
              </tbody>
            </table>
            <button :aria-expanded="showAll" v-if="filteredTypes.length > 10" type="button" class="entrance-more app-disclosure app-disclosure--caret" @click="showAll = !showAll">{{ showAll ? '收起' : `展开全部 ${filteredTypes.length} 个题型` }}</button>
          </section>
          <section class="entrance-block">
            <h3>卷面地图</h3>
            <p class="entrance-profile__meta">{{ multi ? '每年一列，按题位对齐；↔ 表示与前一年同题位同题型。点格子在右侧看题。' : '一套卷按卷面顺序排列；星标往年卷后自动增加年份列。' }}</p>
            <table class="entrance-table entrance-map">
              <thead><tr><th>题位</th><th v-for="paper in usedAsc" :key="paper.id">{{ paper.year }}</th><th v-if="multi">最近变化</th></tr></thead>
              <tbody>
                <tr v-for="row in data.positions" :key="row.key">
                  <th>{{ row.label }}</th>
                  <td v-for="(paper, i) in usedAsc" :key="paper.id" class="entrance-map__cell">
                    <button v-if="cellOf(row, paper.id)" type="button" class="entrance-cellbtn" :class="[STATE_CLASS[cellOf(row, paper.id)!.learned], { 'is-sel': selected.occ?.question_id === cellOf(row, paper.id)!.question_id || (selectedRow && cellOf(row, paper.id)!.type_row_key === selectedRow.key && !selected.occ), 'is-dim': filter !== 'all' && cellOf(row, paper.id)!.learned !== filter }]" @click="selectCell(cellOf(row, paper.id)!, paper.id)">
                      <span v-if="sameAsPrev(row, i)" class="entrance-same">↔ </span>{{ cellName(cellOf(row, paper.id)!) }}
                      <small>{{ cellOf(row, paper.id)!.points ?? '?' }} 分 · 难度 {{ cellOf(row, paper.id)!.difficulty ?? '待核对' }} · {{ STATE_TEXT[cellOf(row, paper.id)!.learned] }}</small>
                    </button>
                  </td>
                  <td v-if="multi" class="entrance-map__chg">{{ changeText(row) }}</td>
                </tr>
              </tbody>
            </table>
          </section>
          <section class="entrance-block entrance-trends" aria-labelledby="entrance-trend-title">
            <h3 id="entrance-trend-title">历年对比</h3>
            <p class="entrance-profile__meta">比较 {{ years.join('、') }} 年参照卷的整卷情况，不随上方已学筛选变化，也不预测下一年。</p>
            <div class="entrance-trend-grid">
              <section class="entrance-trend-section entrance-difficulty" aria-labelledby="entrance-difficulty-title">
                <h4 id="entrance-difficulty-title">平均难度</h4>
                <p class="entrance-chart-note">难度 1–10，数值越大越难；按整题等权平均。</p>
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
                  <p class="entrance-difficulty-meta">
                    <span>纳入 {{ paperDiffStats.get(paper.id)?.count ?? 0 }}/{{ paperDiffStats.get(paper.id)?.total ?? 0 }} 题</span>
                    <span>难度 ≥7：{{ paperDiffStats.get(paper.id)?.hard ?? 0 }} 题</span>
                  </p>
                  <button v-if="paperDiffStats.get(paper.id)?.hardest" type="button" class="entrance-hardest" :disabled="!typeRowFor(paperDiffStats.get(paper.id)!.hardest!)" @click="showHardest(paperDiffStats.get(paper.id)!.hardest!, paper.id)">
                    最难 · {{ paperDiffStats.get(paper.id)!.hardest!.position }} <b>{{ paperDiffStats.get(paper.id)!.hardest!.difficulty }}</b><span class="app-action-label">看题</span>
                  </button>
                  <p v-else class="entrance-chart-note">难度待核对，暂不计算平均值。</p>
                </div>
                <p class="entrance-chart-note">缺失或无效难度不计入平均值；≥7 题数仅统计已标难度的题。</p>
              </section>
              <section class="entrance-trend-section entrance-structure" aria-label="卷面结构">
                <h4>卷面结构</h4>
                <p class="entrance-chart-note">条长表示分值占比，每段标出分值。</p>
                <div v-for="paper in usedAsc" :key="paper.id" class="entrance-structure-row">
                  <div class="entrance-chart-row-head"><strong>{{ paper.year }}</strong><span>{{ paper.question_count }} 题 · 已知 {{ paper.total_points }} 分</span></div>
                  <div class="entrance-stack entrance-structure-stack" :aria-label="`${paper.year} 卷面分值结构`">
                    <span v-for="(form, i) in FORMS" :key="form" :class="`is-form-${i}`" :style="{ flex: structureOf(paper.id, form).points }" :title="`${form} ${structureOf(paper.id, form).count} 题 / ${structureOf(paper.id, form).points} 分`">
                      <template v-if="structureOf(paper.id, form).points">{{ structureOf(paper.id, form).points }}</template>
                    </span>
                  </div>
                  <p class="entrance-structure-counts"><span v-for="(form, i) in FORMS" :key="form"><i :class="`is-form-${i}`" />{{ form }} {{ structureOf(paper.id, form).count }} 题</span></p>
                </div>
                <p v-if="data.gaps.missing_points" class="entrance-chart-note">{{ data.gaps.missing_points }} 道题分值待核对，图中只计已知分值。</p>
              </section>
              <section class="entrance-trend-section entrance-volume-section" aria-label="各册分值">
                <h4>各册分值</h4>
                <p class="entrance-chart-note">按题目主要小节所属册统计；条长为该册分值 ÷ 本卷已知总分。</p>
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
                <h4 id="entrance-changes-title">{{ newestYear }} 题型变化</h4>
                <p v-if="multi" class="entrance-chart-note">与 {{ years.slice(0, -1).join('、') }} 年参照卷比较。每行一个题型，圆点表示当年出现；点击题型看题。</p>
                <div v-if="multi" class="entrance-change-groups" :style="{ '--entrance-year-count': years.length }">
                  <section v-for="group in typeChanges" :key="group.key" class="entrance-change-group" :class="`is-${group.key}`" :aria-label="group.label">
                    <header><h5>{{ group.label }} <b>{{ group.rows.length }}</b><span> 个题型</span></h5><p>{{ group.description }}</p></header>
                    <div v-if="group.rows.length" class="entrance-change-axis" aria-hidden="true"><span>题型</span><span v-for="year in years" :key="year">{{ year }}</span></div>
                    <ul>
                      <li v-for="row in expandedChanges[group.key] ? group.rows : group.rows.slice(0, 6)" :key="row.key">
                        <button type="button" class="entrance-change-item" :aria-pressed="selected.key === row.key" @click="showTrendType(row)">
                          <span class="app-action-label">{{ displayName(row.name) }}</span>
                          <span v-for="year in years" :key="year" class="entrance-change-presence" :aria-label="`${year} 年${row.years.includes(year) ? '出现' : '未出现'}`"><i v-if="row.years.includes(year)" aria-hidden="true" /><span v-else aria-hidden="true">—</span></span>
                        </button>
                      </li>
                    </ul>
                    <p v-if="!group.rows.length" class="entrance-chart-note">本批参照卷没有{{ group.label }}的题型。</p>
                    <button v-if="group.rows.length > 6" type="button" class="entrance-change-more app-disclosure app-disclosure--caret" :aria-expanded="Boolean(expandedChanges[group.key])" @click="expandedChanges[group.key] = !expandedChanges[group.key]">{{ expandedChanges[group.key] ? '收起列表' : `展开全部 ${group.rows.length} 个题型` }}</button>
                  </section>
                </div>
                <p v-else class="entrance-note">只有 1 套参照卷，无法比较。再星标 2 套年份已知的往年深圳中考卷，这里显示新出现与未出现的题型。</p>
              </section>
            </div>
          </section>
        </div>
        <div ref="detailAnchor" class="entrance-profile__detail"><EntranceQuestionDetail :row="selectedRow" :occurrence="selected.occ" :cell="currentCell"
          :volumes="catalog" :selected-order="selectedOrder" :newest-year="newestYear" :year-count="years.length"
          @select="onSelectOccurrence" /></div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.entrance-profile { flex: 1; min-height: 0; overflow: auto; }
.entrance-profile__layout > div { min-width: 0; overflow-x: auto; }
.entrance-profile__detail { scroll-margin-top: 20px; }
.entrance-profile h3 { font-size: 16px; margin: 0 0 4px; }
.entrance-profile h4 { font-size: 14px; margin: 0 0 6px; }
.entrance-profile__top { margin-block-end: var(--space-3); }
.entrance-profile__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-4);
  padding: var(--space-2) var(--space-3);
}
.entrance-profile__header h2 { font-size: var(--font-size-h3); }
.entrance-profile__scope { margin: 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.entrance-profile__actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.entrance-profile__actions :deep(.app-button .t-button__text) { display: inline-flex; align-items: center; gap: var(--space-2); }
.entrance-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-5);
  padding: var(--space-1) var(--space-3);
  border-block-start: 1px solid var(--color-border-subtle);
  background: var(--color-bg-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-variant-numeric: tabular-nums;
}
.entrance-strip p { margin: 0; }
.entrance-strip strong { color: var(--color-text-primary); font-weight: var(--font-weight-semibold); }
.entrance-strip__reference { display: flex; align-items: center; gap: var(--space-1); }
.entrance-strip__latest { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); }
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
  font-size: var(--font-size-caption);
  line-height: var(--line-height-body);
}
:global(.entrance-sources p) { margin: var(--space-2) 0 0; color: var(--color-text-secondary); }
.entrance-profile__meta { color: var(--color-text-secondary); line-height: 1.7; font-size: 13px; margin: 4px 0 10px; }
.entrance-filters { margin-block-end: var(--space-3); }
.entrance-block { background: var(--color-bg-surface); border: 1px solid var(--color-border-default); border-radius: 8px; padding: 14px 16px; margin-bottom: 16px; }
.entrance-table { border-collapse: collapse; width: 100%; font-size: var(--font-size-caption); }
.entrance-table th, .entrance-table td { border-bottom: 1px solid var(--color-border-subtle); padding: 6px 8px; text-align: left; vertical-align: middle; }
.entrance-table tr > * + * { border-inline-start: 1px solid var(--color-border-default); }
.entrance-table thead th { background: var(--color-bg-subtle); color: var(--color-text-secondary); font-weight: 600; white-space: nowrap; }
.entrance-row { cursor: pointer; }
.entrance-row td:nth-child(n+2):not(:last-child) { white-space: nowrap; }
.entrance-row:hover { background: var(--color-bg-subtle); }
.entrance-row.is-sel { background: var(--color-accent-subtle); }
.entrance-row:focus-visible, .entrance-cellbtn:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 1px; }
.entrance-dots i { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 3px; background: var(--color-border-default); }
.entrance-dots i.is-on { background: var(--color-accent); }
.entrance-tag { display: inline-block; padding: 0 6px; margin: 1px 4px 1px 0; border-radius: 10px; font-size: var(--font-size-caption); line-height: 18px; background: var(--color-info-subtle); color: var(--color-info); white-space: nowrap; }
.entrance-tag.is-hot { background: var(--color-danger-subtle); color: var(--color-danger); }
.entrance-tag.is-new { background: var(--color-accent-subtle); color: var(--color-accent); }
.entrance-tag.is-gone { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-state { display: inline-block; padding: 0 6px; border-radius: 4px; font-size: var(--font-size-caption); white-space: nowrap; }
.entrance-state.is-learned { background: var(--color-success-subtle); color: var(--color-success); }
.entrance-state.is-partial { background: var(--color-warning-subtle); color: var(--color-warning); }
.entrance-state.is-unlearned { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-more { margin-top: 6px; font-size: var(--font-size-caption); color: var(--color-accent); background: none; border: none; cursor: pointer; padding: 0; }
.entrance-map__cell { padding: 4px; }
.entrance-cellbtn { display: block; width: 100%; text-align: left; border: 1px solid var(--color-border-default); border-left-width: 4px; border-radius: 4px; padding: 3px 6px; background: var(--color-bg-surface); cursor: pointer; font: inherit; font-size: var(--font-size-caption); }
.entrance-cellbtn.is-learned { border-left-color: var(--color-success); }
.entrance-cellbtn.is-partial { border-left-color: var(--color-warning); }
.entrance-cellbtn.is-unlearned { border-left-color: var(--color-border-strong); color: var(--color-text-muted); }
.entrance-cellbtn.is-sel { outline: 2px solid var(--color-accent); }
.entrance-cellbtn.is-dim { opacity: .3; }
.entrance-cellbtn small { color: var(--color-text-secondary); display: block; }
.entrance-same { color: var(--color-accent); font-weight: 600; }
.entrance-map__chg { font-size: var(--font-size-caption); color: var(--color-text-secondary); white-space: nowrap; }
.entrance-trends { container: entrance-trends / inline-size; }
.entrance-trend-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: 32px; margin-top: 24px; }
.entrance-trend-section { min-width: 0; padding-bottom: 24px; font-size: var(--font-size-caption); font-variant-numeric: tabular-nums; }
.entrance-trend-section h4 { font-size: var(--font-size-body); font-weight: 600; }
.entrance-chart-note { margin: 4px 0 16px; color: var(--color-text-secondary); font-size: var(--font-size-caption); line-height: 1.6; }
.entrance-difficulty-axis { display: flex; justify-content: space-between; margin: 0 54px 0 68px; color: var(--color-text-secondary); }
.entrance-difficulty-row { padding: 16px 0; border-bottom: 1px solid var(--color-border-subtle); }
.entrance-difficulty-main { display: grid; grid-template-columns: 56px minmax(0, 1fr) 42px; align-items: center; gap: 12px; }
.entrance-difficulty-main > strong { font-size: var(--font-size-dense); }
.entrance-difficulty-track { position: relative; height: 10px; background: var(--color-bg-subtle); border-radius: 3px; }
.entrance-difficulty-fill { display: block; height: 100%; border-radius: inherit; background: var(--color-accent); }
.entrance-difficulty-dot { position: absolute; top: 50%; width: 14px; height: 14px; border: 2px solid var(--color-bg-surface); border-radius: 50%; background: var(--color-accent); transform: translate(-50%, -50%); }
.entrance-average { text-align: right; font-size: var(--font-size-h2); line-height: 1.2; }
.entrance-difficulty-meta { display: flex; flex-wrap: wrap; gap: 4px 16px; margin: 8px 0 0 68px; color: var(--color-text-secondary); }
.entrance-hardest { display: flex; align-items: center; gap: 8px; min-height: 32px; margin: 4px 0 0 68px; border: 0; padding: 3px 0; background: none; color: var(--color-text-secondary); font: inherit; cursor: pointer; text-align: left; }
.entrance-hardest > span { color: var(--color-accent); }
.entrance-hardest:hover { color: var(--color-accent); }
.entrance-hardest:disabled { cursor: default; }
.entrance-hardest:disabled > span { display: none; }
.entrance-difficulty > .entrance-chart-note:last-child { margin: 12px 0 0; }
.entrance-chart-row-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 10px; }
.entrance-chart-row-head > strong { font-size: var(--font-size-dense); }
.entrance-chart-row-head > span { color: var(--color-text-secondary); }
.entrance-structure-row { padding: 16px 0; border-bottom: 1px solid var(--color-border-subtle); }
.entrance-stack { display: flex; overflow: hidden; border-radius: 4px; background: var(--color-bg-subtle); }
.entrance-stack > span { height: 100%; min-width: 0; }
.entrance-structure-stack { height: 32px; }
.entrance-structure-stack > span { display: flex; align-items: center; justify-content: center; color: var(--color-bg-surface); font-weight: 600; }
.entrance-structure-stack > span + span { border-left: 2px solid var(--color-bg-surface); }
.entrance-structure-stack .is-form-0 { color: var(--color-text-primary); }
.is-form-0 { background: var(--color-chart-soft); }
.is-form-1 { background: var(--color-chart-strong); }
.is-form-2 { background: var(--color-accent); }
.entrance-structure-counts { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 10px 0 0; color: var(--color-text-secondary); }
.entrance-structure-counts > span { display: inline-flex; align-items: center; gap: 5px; }
.entrance-structure-counts i, .entrance-volume-values i { display: inline-block; flex-shrink: 0; width: 10px; height: 10px; border-radius: 2px; }
.entrance-volume-section, .entrance-changes { grid-column: 1 / -1; border-top: 1px solid var(--color-border-default); padding-top: 24px; }
.entrance-volume-row { display: grid; grid-template-columns: 56px minmax(0, 1fr) 64px; gap: 12px; align-items: center; margin-bottom: 12px; }
.entrance-volume-row > span { text-align: right; color: var(--color-text-secondary); }
.entrance-volume-stack { height: 26px; }
.entrance-volume-stack > span { flex-shrink: 0; border-right: 2px solid var(--color-bg-surface); }
.entrance-volume-stack > span:last-child { border-right: 0; }
.entrance-volume-stack .is-unassigned { background: var(--color-border-strong); }
.entrance-volume-values { border-collapse: collapse; width: 100%; margin-top: 18px; }
.entrance-volume-values th, .entrance-volume-values td { border-bottom: 1px solid var(--color-border-subtle); padding: 7px 10px; text-align: right; }
.entrance-volume-values th:first-child { text-align: left; }
.entrance-volume-values thead { color: var(--color-text-secondary); }
.entrance-volume-values tbody th { font-weight: 500; }
.entrance-volume-values i { margin-right: 8px; }
.entrance-changes { padding-bottom: 0; }
.entrance-change-groups { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 28px; }
.entrance-change-group { min-width: 0; }
.entrance-change-group h5 { margin: 0; font-size: var(--font-size-dense); font-weight: 600; }
.entrance-change-group h5 b { margin-left: 8px; font-size: var(--font-size-h2); font-weight: 600; }
.entrance-change-group h5 span { color: var(--color-text-secondary); font-size: var(--font-size-caption); font-weight: 400; }
.entrance-change-group.is-new h5 { color: var(--color-accent); }
.entrance-change-group header p { margin: 4px 0 16px; color: var(--color-text-secondary); line-height: 1.6; }
.entrance-change-group ul { list-style: none; margin: 0; padding: 0; }
.entrance-change-axis, .entrance-change-item { display: grid; grid-template-columns: minmax(0, 1fr) repeat(var(--entrance-year-count), 34px); align-items: center; gap: 6px; }
.entrance-change-axis { padding: 0 8px 8px; font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.entrance-change-axis > span:not(:first-child) { text-align: center; }
.entrance-change-item { width: 100%; min-height: 52px; padding: 10px 8px; border: 0; border-top: 1px solid var(--color-border-subtle); background: none; color: var(--color-text-primary); font: inherit; line-height: 1.6; text-align: left; cursor: pointer; }
.entrance-change-item > span:first-child { overflow-wrap: anywhere; }
.entrance-change-item:hover { background: var(--color-bg-subtle); }
.entrance-change-item[aria-pressed="true"] { background: var(--color-accent-subtle); }
.entrance-change-presence { display: flex; justify-content: center; color: var(--color-text-muted); }
.entrance-change-presence i { width: 9px; height: 9px; border-radius: 50%; background: var(--color-accent); }
.entrance-change-more { min-height: 44px; width: 100%; margin-top: 6px; padding: 8px; border: 0; border-top: 1px solid var(--color-border-subtle); background: none; color: var(--color-accent); font: inherit; cursor: pointer; }
.entrance-change-more:hover { background: var(--color-bg-subtle); }
.entrance-change-item:focus-visible, .entrance-change-more:focus-visible, .entrance-hardest:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; border-radius: 4px; }
@container entrance-trends (max-width: 760px) {
  .entrance-trend-grid, .entrance-change-groups { grid-template-columns: minmax(0, 1fr); }
  .entrance-structure { border-top: 1px solid var(--color-border-default); padding-top: 24px; }
}
.entrance-note { color: var(--color-text-secondary); font-size: var(--font-size-caption); background: var(--color-bg-subtle); padding: 6px 10px; border-radius: 6px; }
@media (min-width: 1200px) {
  .entrance-profile__layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 400px); gap: 24px; align-items: start; }
  .entrance-profile__layout > :last-child { position: sticky; top: 12px; max-height: calc(100vh - 110px); overflow-y: auto; }
}
@media (max-width: 650px) {
  .entrance-block { padding: 14px 12px; }
  .entrance-table { font-size: var(--font-size-caption); }
}
</style>
