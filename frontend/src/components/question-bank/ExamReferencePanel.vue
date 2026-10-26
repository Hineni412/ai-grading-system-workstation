<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { type EntranceCell, type EntranceProfileReport, type EntranceTypeOccurrence, type EntranceTypeRow, type EntranceLearnedState } from '../../api/question-bank'
import { useQuestionBankStore } from '../../stores/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import EntranceQuestionDetail from './EntranceQuestionDetail.vue'

const props = defineProps<{ compact?: boolean }>()
const bank = useQuestionBankStore()
const scope = useCurriculumScopeStore()
const summary = ref<Awaited<ReturnType<typeof bank.loadExamReference>> | null>(null)
const data = ref<EntranceProfileReport | null>(null)
const error = ref('')
const loading = ref(false)
const filter = ref<'all' | EntranceLearnedState>('all')
const showAll = ref(false)
const selected = ref<{ key: string | null; occ: EntranceTypeOccurrence | null }>({ key: null, occ: null })
let controller: AbortController | null = null
let lastVolume: string | undefined

async function load() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const volume = props.compact ? undefined : scope.selectedVolumeId ?? undefined
  error.value = ''
  if (!props.compact && !volume) { loading.value = false; data.value = null; return }
  if (!props.compact && volume !== lastVolume) {
    lastVolume = volume
    filter.value = 'all'
    showAll.value = false
  }
  loading.value = true
  try {
    if (props.compact) {
      const result = await bank.loadExamReference(volume, request.signal)
      if (!request.signal.aborted) summary.value = result
    } else {
      const cached = bank.entranceProfiles.get(volume!)
      if (cached) data.value = cached
      const result = await bank.loadEntranceProfile(volume!, request.signal)
      if (!request.signal.aborted) { data.value = result; ensureSelection() }
    }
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
const scopeText = computed(() => data.value ? `学期范围：${data.value.scope.map(v => v.label).join('、')}（先本学期，后此前学期）` : '')
const VOLUME_COLORS = ['#93c5fd', '#60a5fa', '#2563eb', '#a78bfa', '#f59e0b', '#ef4444', '#10b981']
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
const newInNewest = computed(() => types.value.filter(t => t.tags.includes('new_in_newest')).map(t => t.name))
const absentInNewest = computed(() => types.value.filter(t => t.tags.includes('absent_in_newest')).map(t => t.name))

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
}
function onSelectOccurrence(occ: EntranceTypeOccurrence) {
  selected.value.occ = occ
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
  const out = new Map<number, { avg: number | null; hard: number; hardest: EntranceCell | null }>()
  for (const paper of usedPapers.value) {
    const cells = (data.value?.positions ?? []).map(r => r.cells[String(paper.id)]).filter((c): c is EntranceCell => Boolean(c))
    const diffs = cells.map(c => c.difficulty).filter((d): d is number => d != null)
    const hardest = cells.filter(c => c.difficulty != null).sort((a, b) => (b.difficulty ?? 0) - (a.difficulty ?? 0))[0] ?? null
    out.set(paper.id, {
      avg: diffs.length ? diffs.reduce((s, d) => s + d, 0) / diffs.length : null,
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
      <div><h2>中考考情</h2><p class="entrance-profile__meta">{{ scopeText }}</p></div>
      <div class="entrance-profile__header-side">
        <RouterLink class="entrance-profile__manage" :to="{ query: { tab: 'paper' } }">星标管理</RouterLink>
        <details class="entrance-profile__sources"><summary>参照来源与统计口径</summary>
          <div v-if="data">
            <p>参加分析：{{ usedPapers.map(p => `${p.title}（${p.year ?? '年份待核对'}${p.is_recall ? '·回忆版' : ''}）`).join('、') || '无' }}</p>
            <p v-if="data.reference.unused.length">未纳入：{{ data.reference.unused.map(p => `${p.title}（${p.reason}）`).join('、') }}</p>
            <p v-if="data.gaps.missing_type || data.gaps.missing_knowledge || data.gaps.missing_difficulty || data.gaps.missing_points || data.gaps.pending_years" role="status">
              资料缺口：{{ [data.gaps.missing_type ? `${data.gaps.missing_type} 题缺题型` : '', data.gaps.missing_knowledge ? `${data.gaps.missing_knowledge} 题缺直接知识` : '', data.gaps.missing_difficulty ? `${data.gaps.missing_difficulty} 题缺难度` : '', data.gaps.missing_points ? `${data.gaps.missing_points} 题分值待核对` : '', data.gaps.pending_years ? `${data.gaps.pending_years} 套年份待核对` : ''].filter(Boolean).join('；') }}
            </p>
            <p>出现＝该题型在几套卷中出现，同卷多题计一次；题位按作答形式与题序对齐；同型题＝主题型相同的题，按题目记录计数；年份权重只用于同出现次数的排序；一套卷时写“本卷出现”，多套写“N 年都出现”，不使用“必考”“趋势确定”。</p>
          </div>
        </details>
      </div>
    </header>
    <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="在左侧当前考试中选择学期，查看累计学期范围内的中考考情。" />
    <StatePanel v-else-if="loading && !data" kind="loading" title="正在读取中考考情" />
    <StatePanel v-else-if="error" kind="error" :title="error"><AppButton @click="load">重试</AppButton></StatePanel>
    <StatePanel v-else-if="!usedPapers.length" kind="empty" title="先星标深圳中考真题卷" description="去重后取最近 3 个年份已知的套卷参加分析；其余星标卷列在下方并注明原因。" />
    <template v-else-if="data && strip">
      <div class="entrance-strip">
        <span>参照 <b>{{ years.length }}</b> 套：{{ years.join('、') }}</span>
        <span>{{ strip.newest.year }} 卷：已学 <b>{{ strip.learnedCount }}</b> 题 {{ strip.learnedPoints }} 分 · 含后续内容 <b>{{ strip.partialCount }}</b> 题 {{ strip.partialPoints }} 分 · 未学 <b>{{ strip.unlearnedCount }}</b> 题 {{ strip.unlearnedPoints }} 分<template v-if="strip.unknownCount"> · 待核对 <b>{{ strip.unknownCount }}</b> 题 {{ strip.unknownPoints }} 分</template></span>
        <span v-if="multi">{{ years.length }} 年都出现的题型 <b>{{ strip.stableCount }}</b> 个，占 {{ newestYear }} 卷 {{ strip.stablePoints }} 分</span>
      </div>
      <div class="entrance-filters" aria-label="按当前学期筛选">
        <button v-for="item in ([['all','全部'],['learned','只看已学'],['partial','只看含后续内容'],['unlearned','只看未学']] as const)" :key="item[0]" type="button" :class="{ 'is-on': filter === item[0] }" @click="filter = item[0]">{{ item[1] }}</button>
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
            <button v-if="filteredTypes.length > 10" type="button" class="entrance-more" @click="showAll = !showAll">{{ showAll ? '收起' : `展开全部 ${filteredTypes.length} 个题型` }}</button>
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
          <section class="entrance-block">
            <h3>变化趋势</h3>
            <p class="entrance-profile__meta">只陈述本批参照卷的情况，不代表下一年一定如此。</p>
            <div class="entrance-trend-grid">
              <div>
                <h4>卷面结构</h4>
                <table class="entrance-table">
                  <thead><tr><th>年份</th><th>选择</th><th>填空</th><th>解答</th></tr></thead>
                  <tbody>
                    <tr v-for="paper in usedPapers" :key="paper.id">
                      <th>{{ paper.year ?? '年份待核对' }}</th>
                      <td v-for="form in ['选择','填空','解答']" :key="form">{{ structureOf(paper.id, form).count }} 题 / {{ structureOf(paper.id, form).points }} 分</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <div>
                <h4>难度</h4>
                <p v-for="paper in usedPapers" :key="paper.id" class="entrance-trend__diff">
                  {{ paper.year ?? '年份待核对' }}：<template v-if="paperDiffStats.get(paper.id)?.avg != null"><span class="entrance-diffbar" :style="{ width: `${(paperDiffStats.get(paper.id)!.avg ?? 0) * 14}px` }" />平均 {{ paperDiffStats.get(paper.id)!.avg!.toFixed(1) }} · 难度不低于 7 的 {{ paperDiffStats.get(paper.id)!.hard }} 题<template v-if="paperDiffStats.get(paper.id)!.hardest"> · 最难 {{ paperDiffStats.get(paper.id)!.hardest!.position }} {{ paperDiffStats.get(paper.id)!.hardest!.difficulty }}</template></template><template v-else>难度待核对</template>
                </p>
              </div>
              <div>
                <h4>各册分值（按题目主要小节所属册）</h4>
                <div v-for="paper in usedAsc" :key="paper.id" class="entrance-trend__vols">
                  <span class="entrance-trend__vols-year">{{ paper.year }}</span>
                  <div class="entrance-stack"><span v-for="v in volumeBars" :key="v.id" :style="{ width: `${(v.years[String(paper.year)] ?? 0)}%`, background: volumeColor(v.id) }" :title="`${v.label} ${v.years[String(paper.year)] ?? 0} 分`" /></div>
                </div>
                <p class="entrance-legend"><span v-for="v in volumeBars" :key="v.id"><i :style="{ background: volumeColor(v.id) }" />{{ v.label }}</span></p>
              </div>
              <div>
                <h4>题型变化</h4>
                <template v-if="multi">
                  <p><b>{{ newestYear }} 新出现</b>（{{ newInNewest.length }}）：{{ newInNewest.map(displayName).join('、') || '无' }}</p>
                  <p><b>{{ newestYear }} 未出现</b>（{{ absentInNewest.length }}）：{{ absentInNewest.map(displayName).join('、') || '无' }}</p>
                </template>
                <p v-else class="entrance-note">只有 1 套参照卷，无法比较。再星标 2 套年份已知的往年深圳中考卷，这里显示新出现与未出现的题型。</p>
              </div>
            </div>
          </section>
        </div>
        <EntranceQuestionDetail :row="selectedRow" :occurrence="selected.occ" :cell="currentCell"
          :volumes="catalog" :selected-order="selectedOrder" :newest-year="newestYear" :year-count="years.length"
          @select="onSelectOccurrence" />
      </div>
    </template>
  </section>
</template>

<style scoped>
.exam-reference-note { color: var(--color-text-secondary); font-size: 13px; padding: 6px 12px; }
.entrance-profile { padding: 20px; overflow: auto; }
.entrance-profile h2 { font-size: 20px; margin: 0; }
.entrance-profile h3 { font-size: 16px; margin: 0 0 4px; }
.entrance-profile h4 { font-size: 14px; margin: 0 0 6px; }
.entrance-profile__header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
.entrance-profile__header-side { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; }
.entrance-profile__manage { font-size: 13px; }
.entrance-profile__sources { font-size: 13px; }
.entrance-profile__sources summary { cursor: pointer; color: var(--color-accent); }
.entrance-profile__sources > div { margin-top: 6px; padding: 10px 12px; background: var(--color-bg-surface); border: 1px solid var(--color-border-default); border-radius: 6px; max-width: 420px; color: var(--color-text-secondary); font-size: 13px; }
.entrance-profile__meta { color: var(--color-text-secondary); line-height: 1.7; font-size: 13px; margin: 4px 0 10px; }
.entrance-strip { display: flex; gap: 20px; flex-wrap: wrap; margin: 12px 0 10px; padding: 10px 14px; background: var(--color-bg-surface); border: 1px solid var(--color-border-default); border-radius: 8px; font-size: 13px; }
.entrance-strip b { font-size: 15px; }
.entrance-filters { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
.entrance-filters button { font: inherit; font-size: 12px; padding: 2px 10px; border: 1px solid var(--color-border-default); border-radius: 14px; background: var(--color-bg-surface); cursor: pointer; }
.entrance-filters button.is-on { border-color: var(--color-accent); color: var(--color-accent); background: var(--color-accent-subtle); }
.entrance-block { background: var(--color-bg-surface); border: 1px solid var(--color-border-default); border-radius: 8px; padding: 14px 16px; margin-bottom: 16px; }
.entrance-table { border-collapse: collapse; width: 100%; font-size: 13px; }
.entrance-table th, .entrance-table td { border-bottom: 1px solid var(--color-border-subtle); padding: 6px 8px; text-align: left; vertical-align: middle; }
.entrance-table thead th { color: var(--color-text-secondary); font-weight: 600; white-space: nowrap; }
.entrance-row { cursor: pointer; }
.entrance-row td:nth-child(n+2):not(:last-child) { white-space: nowrap; }
.entrance-row:hover { background: var(--color-bg-subtle); }
.entrance-row.is-sel { background: var(--color-accent-subtle); }
.entrance-row:focus-visible, .entrance-cellbtn:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 1px; }
.entrance-dots i { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 3px; background: var(--color-border-default); }
.entrance-dots i.is-on { background: var(--color-accent); }
.entrance-tag { display: inline-block; padding: 0 6px; margin: 1px 4px 1px 0; border-radius: 10px; font-size: 12px; line-height: 18px; background: var(--color-info-subtle); color: var(--color-info); white-space: nowrap; }
.entrance-tag.is-hot { background: var(--color-danger-subtle); color: var(--color-danger); }
.entrance-tag.is-new { background: var(--color-accent-subtle); color: var(--color-accent); }
.entrance-tag.is-gone { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-state { display: inline-block; padding: 0 6px; border-radius: 4px; font-size: 12px; white-space: nowrap; }
.entrance-state.is-learned { background: var(--color-success-subtle); color: var(--color-success); }
.entrance-state.is-partial { background: var(--color-warning-subtle); color: var(--color-warning); }
.entrance-state.is-unlearned { background: var(--color-bg-subtle); color: var(--color-text-muted); }
.entrance-more { margin-top: 6px; font-size: 12px; color: var(--color-accent); background: none; border: none; cursor: pointer; padding: 0; }
.entrance-map__cell { padding: 4px; }
.entrance-cellbtn { display: block; width: 100%; text-align: left; border: 1px solid var(--color-border-default); border-left-width: 4px; border-radius: 4px; padding: 3px 6px; background: var(--color-bg-surface); cursor: pointer; font: inherit; font-size: 12px; }
.entrance-cellbtn.is-learned { border-left-color: var(--color-success); }
.entrance-cellbtn.is-partial { border-left-color: var(--color-warning); }
.entrance-cellbtn.is-unlearned { border-left-color: var(--color-border-strong); color: var(--color-text-muted); }
.entrance-cellbtn.is-sel { outline: 2px solid var(--color-accent); }
.entrance-cellbtn.is-dim { opacity: .3; }
.entrance-cellbtn small { color: var(--color-text-secondary); display: block; }
.entrance-same { color: var(--color-accent); font-weight: 600; }
.entrance-map__chg { font-size: 12px; color: var(--color-text-secondary); white-space: nowrap; }
.entrance-trend-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
.entrance-trend__diff { font-size: 13px; margin: 4px 0; }
.entrance-diffbar { display: inline-block; height: 8px; background: var(--color-accent); border-radius: 2px; vertical-align: middle; margin-right: 6px; }
.entrance-trend__vols { display: flex; align-items: center; gap: 8px; margin: 2px 0 8px; font-size: 13px; }
.entrance-stack { display: flex; height: 16px; border-radius: 3px; overflow: hidden; flex: 1; }
.entrance-stack span { display: block; height: 100%; }
.entrance-legend { font-size: 12px; color: var(--color-text-secondary); }
.entrance-legend i { display: inline-block; width: 10px; height: 10px; margin: 0 3px 0 8px; border-radius: 2px; vertical-align: -1px; }
.entrance-note { color: var(--color-text-secondary); font-size: 12px; background: var(--color-bg-subtle); padding: 6px 10px; border-radius: 6px; }
@media (min-width: 1200px) {
  .entrance-profile__layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(340px, 400px); gap: 24px; align-items: start; }
  .entrance-profile__layout > :last-child { position: sticky; top: 12px; max-height: calc(100vh - 110px); overflow-y: auto; }
}
@media (max-width: 650px) { .entrance-table { font-size: 12px; } }
</style>
