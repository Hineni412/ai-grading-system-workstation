<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref } from 'vue'
import { knowledgeLeafLabel, type CurriculumVolume } from '../../api/question-bank'
import { trainingTargetNodeKinds, trainingSourceReferenceCount, type TrainingReadDiagnosis } from '../../api/training'
import { ChevronDown } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
interface RangePoint {
  key: string
  label: string
  weak: number
  unsteady: number
  weakStudentIds: string[]
}

type Tier = 'weak' | 'unsteady' | 'stable' | 'insufficient'
const props = withDefaults(defineProps<{ volume: CurriculumVolume | null; diagnosis: TrainingReadDiagnosis; studentIds?: string[]; basisSelected?: boolean;
  purpose?: 'training' | 'handout' | 'wrong_book'; progressId?: string; learnedKeys?: string[]; targetNames?: string[]; targetLabel?: string; lockedTargetKey?: string; canUndo?: boolean }>(),
  { studentIds: () => [], basisSelected: false, targetNames: () => [] })
const rangeKeys = defineModel<string[]>('rangeKeys', { default: () => [] })
const emit = defineEmits<{
  'clear-target': []
  undo: []
  'focus-type': [payload: { key: string; sectionKey: string; studentIds: string[] }]
}>()
const expanded = ref<string[]>([])
const labels: Record<Tier, string> = { weak: '明显薄弱', unsteady: '还不稳', stable: '较稳定', insufficient: '证据不足' }
const tiers: Tier[] = ['weak', 'unsteady', 'stable', 'insufficient']
const chapters = computed(() => [...(props.volume?.chapters ?? [])].sort((a, b) => a.order - b.order))
const selectedProgress = computed(() => chapters.value.find(chapter => chapter.id === props.progressId))
const selectedStudents = computed(() => props.diagnosis.students.filter(student => props.studentIds?.includes(student.student_id)))
const statistics = computed(() => {
  const nodes = new Map((props.diagnosis.knowledge_catalog ?? []).map(node => [node.knowledge_key, node]))
  // Typed releases count question types per section; legacy releases count skills/topics.
  const listed = trainingTargetNodeKinds(props.diagnosis.target_kind)
  const sections = new Set(chapters.value.flatMap(chapter => chapter.sections.map(section => section.knowledge_id)))
  const ancestry = new Map<string, string>()
  const sectionFor = (start: string) => {
    if (ancestry.has(start)) return ancestry.get(start)!
    let key: string | null | undefined = start
    const seen = new Set<string>()
    while (key && !sections.has(key) && !seen.has(key)) { seen.add(key); key = nodes.get(key)?.parent_knowledge_key }
    const found = key && sections.has(key) ? key : ''
    ancestry.set(start, found); return found
  }
  const people = new Map<string, Map<string, Tier>>()
  const points = new Map<string, Map<string, RangePoint>>()
  for (const student of selectedStudents.value) {
    const seen = new Set<string>()
    for (const point of student.weak_points) {
      if (seen.has(point.knowledge_key)) continue
      seen.add(point.knowledge_key)
      const node = nodes.get(point.knowledge_key)
      if (!listed.includes(node?.node_kind ?? '') || !(point.observation_count || point.evidence_count || trainingSourceReferenceCount(point))) continue
      const key = sectionFor(point.knowledge_key)
      if (!key) continue
      const tier = point.tier ?? 'insufficient'
      const members = people.get(key) ?? new Map<string, Tier>()
      const previous = members.get(student.student_id)
      if (!previous || tiers.indexOf(tier) < tiers.indexOf(previous)) members.set(student.student_id, tier)
      people.set(key, members)
      const sectionPoints = points.get(key) ?? new Map<string, RangePoint>()
      const counts: RangePoint = sectionPoints.get(point.knowledge_key) ?? {
        key: point.knowledge_key, label: knowledgeLeafLabel(point.knowledge_point),
        weak: 0, unsteady: 0, weakStudentIds: [],
      }
      if (tier === 'weak') counts.weakStudentIds.push(student.student_id)
      if (tier === 'weak' || tier === 'unsteady') counts[tier] += 1
      sectionPoints.set(point.knowledge_key, counts); points.set(key, sectionPoints)
    }
  }
  const bySection = new Map([...sections].map(key => {
    const members = people.get(key) ?? new Map<string, Tier>()
    return [key, { total: members.size, counts: Object.fromEntries(tiers.map(tier => [tier, [...members.values()].filter(value => value === tier).length])) as Record<Tier, number>,
      points: [...(points.get(key)?.values() ?? [])] }]
  }))
  return { bySection, members: people }
})
const chapterStatsMap = computed(() => new Map(chapters.value.map(chapter => {
  const members = new Map<string, Tier>()
  for (const section of chapter.sections) {
    // 章内每人取各节最弱档位的最弱一档
    for (const [studentId, tier] of statistics.value.members.get(section.knowledge_id) ?? []) {
      const previous = members.get(studentId)
      if (!previous || tiers.indexOf(tier) < tiers.indexOf(previous)) members.set(studentId, tier)
    }
  }
  return [chapter.knowledge_id, { total: members.size,
    counts: Object.fromEntries(tiers.map(tier => [tier, [...members.values()].filter(value => value === tier).length])) as Record<Tier, number> }]
})))
function chapterStats(chapter: CurriculumVolume['chapters'][number]) {
  return chapterStatsMap.value.get(chapter.knowledge_id)
    ?? { total: 0, counts: { weak: 0, unsteady: 0, stable: 0, insufficient: 0 } }
}
function sectionStats(key: string) {
  return statistics.value.bySection.get(key)
    ?? { total: 0, counts: { weak: 0, unsteady: 0, stable: 0, insufficient: 0 }, points: [] as RangePoint[] }
}
function toggleSection(key: string) {
  const chapter = chapters.value.find(item => item.sections.some(section => section.knowledge_id === key))
  const keys = chapter && rangeKeys.value.includes(chapter.knowledge_id)
    ? [...rangeKeys.value.filter(item => item !== chapter.knowledge_id), ...chapter.sections.map(section => section.knowledge_id)]
    : rangeKeys.value
  rangeKeys.value = keys.includes(key) ? keys.filter(item => item !== key) : [...new Set([...keys, key])]
}
function chapterChecked(chapter: CurriculumVolume['chapters'][number]) { return rangeKeys.value.includes(chapter.knowledge_id) || (chapter.sections.length > 0 && chapter.sections.every(section => rangeKeys.value.includes(section.knowledge_id))) }
function partiallyChecked(chapter: CurriculumVolume['chapters'][number]) {
  return !chapterChecked(chapter) && chapter.sections.some(section => rangeKeys.value.includes(section.knowledge_id))
}
const rangeSummary = computed(() => {
  const whole = chapters.value.filter(chapterChecked).length
  const partial = chapters.value.filter(partiallyChecked).reduce((total, chapter) =>
    total + chapter.sections.filter(section => rangeKeys.value.includes(section.knowledge_id)).length, 0)
  return [whole ? `${whole} 章` : '', partial ? `${partial} 节` : ''].filter(Boolean).join(' + ')
})
function toggleChapter(chapter: CurriculumVolume['chapters'][number]) {
  const keys = chapter.sections.map(section => section.knowledge_id)
  const keep = rangeKeys.value.filter(key => key !== chapter.knowledge_id && !keys.includes(key))
  rangeKeys.value = chapterChecked(chapter) ? keep : [...keep, chapter.knowledge_id]
}
function toggleExpanded(key: string) { expanded.value = expanded.value.includes(key) ? expanded.value.filter(item => item !== key) : [...expanded.value, key] }
function unlearned(order: number) { return order > (selectedProgress.value?.order ?? 0) }
const learnedChapters = computed(() => chapters.value.filter(chapter => !unlearned(chapter.order)))
const unlearnedChapters = computed(() => learnedChapters.value.length ? chapters.value.filter(chapter => unlearned(chapter.order)) : [])
const unlearnedOpen = ref(unlearnedChapters.value.some(chapter => rangeKeys.value.includes(chapter.knowledge_id) || chapter.sections.some(section => rangeKeys.value.includes(section.knowledge_id))))
const visibleChapters = computed(() => selectedProgress.value
  ? [...learnedChapters.value, ...(unlearnedOpen.value ? unlearnedChapters.value : [])]
  : chapters.value)
const basisText = computed(() => !props.studentIds?.length ? '筛选结果为空，暂无统计'
  : props.basisSelected ? `按已选 ${props.studentIds.length} 人统计` : `未勾选学生，暂按筛出 ${props.studentIds.length} 人统计`)
function selectLearned() {
  rangeKeys.value = props.learnedKeys ? [...props.learnedKeys]
    : learnedChapters.value.map(chapter => chapter.knowledge_id)
}
</script>
<template>
  <div class="range-block" aria-label="训练范围">
    <div class="paper-block-title">
      <h3>训练范围</h3>
      <AppHelpTooltip label="图例与口径"><p><span v-for="tier in tiers" :key="tier" class="range-legend-item"><i :class="`tier-${tier}`" />{{ labels[tier] }}</span></p><p>每人取本节最弱档位；没有作答观测的学生不计入四档条。未学章节也可勾选。</p></AppHelpTooltip>
      <span class="range-title-actions">
        <AppButton variant="ghost" size="small" :disabled="!learnedChapters.length" @click="selectLearned">全选已学</AppButton>
        <AppButton variant="ghost" size="small" :disabled="!rangeKeys.length" @click="rangeKeys = []">清空</AppButton>
        <AppButton variant="ghost" size="small" aria-label="撤销范围更改" :disabled="!canUndo" @click="emit('undo')">撤销</AppButton>
      </span>
    </div>
    <p v-if="targetNames?.length" class="range-book-note">只练该{{ targetLabel || '训练目标' }}：{{ targetNames.join('、') }} <AppButton variant="ghost" @click="emit('clear-target')">改为整节</AppButton></p>
    <p v-if="purpose === 'wrong_book'" class="range-book-note">全册：全部错题（含未归属章节）；部分章节：仅所选范围。</p>
    <p class="range-stat-basis" role="status"><strong v-if="rangeSummary">已选 {{ rangeSummary }} · </strong>{{ basisText }}</p>
    <TransitionGroup name="fx-disclosure">
      <div v-for="chapter in visibleChapters" :key="chapter.id" class="range-chapter" :class="{ 'is-unlearned': selectedProgress && unlearned(chapter.order) }">
        <div class="range-row range-row-ch">
          <label class="range-row-label"><TCheckbox :aria-label="`选择${chapter.label}`" :checked="chapterChecked(chapter)" :indeterminate="partiallyChecked(chapter)" @change="toggleChapter(chapter)" /><span>{{ chapter.label }}<small v-if="selectedProgress && unlearned(chapter.order)" class="range-unlearned-label"> 未学</small></span></label>
          <div class="range-tier-bar" :aria-label="tiers.map(tier => `${labels[tier]} ${chapterStats(chapter).counts[tier]} 人`).join('，')"><i v-for="tier in tiers" :key="tier" :class="`tier-${tier}`" :style="{ flexGrow: chapterStats(chapter).counts[tier] }" /></div>
          <small class="range-count" :class="{ none: !chapterStats(chapter).total }">{{ chapterStats(chapter).total ? (chapterStats(chapter).counts.weak ? `明显薄弱 ${chapterStats(chapter).counts.weak} 人` : '') : '无作答' }}</small>
          <AppIconButton v-if="chapter.sections.length" type="button" :label="`${expanded.includes(chapter.knowledge_id) ? '收起' : '展开'}${chapter.label}`" :aria-expanded="expanded.includes(chapter.knowledge_id)" variant="secondary" size="compact" class="range-caret" @click="toggleExpanded(chapter.knowledge_id)"><ChevronDown :size="14" aria-hidden="true" /></AppIconButton>
        </div>
        <Transition name="fx-disclosure">
          <div v-if="expanded.includes(chapter.knowledge_id)">
            <div v-for="section in [...chapter.sections].sort((a, b) => a.order - b.order)" :key="section.id" class="range-section">
              <div class="range-row">
                <label class="range-row-label"><TCheckbox :aria-label="`选择${section.label}`" :checked="rangeKeys.includes(section.knowledge_id) || rangeKeys.includes(chapter.knowledge_id)" @change="toggleSection(section.knowledge_id)" /><span>{{ section.label }}</span></label>
                <div class="range-tier-bar" :aria-label="tiers.map(tier => `${labels[tier]} ${sectionStats(section.knowledge_id)?.counts[tier] ?? 0} 人`).join('，')"><i v-for="tier in tiers" :key="tier" :class="`tier-${tier}`" :style="{ flexGrow: sectionStats(section.knowledge_id)?.counts[tier] ?? 0 }" /></div>
                <small class="range-count" :class="{ none: !sectionStats(section.knowledge_id)?.total }">{{ sectionStats(section.knowledge_id)?.total ? (sectionStats(section.knowledge_id)!.counts.weak ? `明显薄弱 ${sectionStats(section.knowledge_id)!.counts.weak} 人` : '') : '无作答' }}</small>
                <AppIconButton type="button" :label="`${expanded.includes(section.knowledge_id) ? '收起' : '展开'}${section.label}`" :aria-expanded="expanded.includes(section.knowledge_id)" variant="secondary" size="compact" class="range-caret" @click="toggleExpanded(section.knowledge_id)"><ChevronDown :size="14" aria-hidden="true" /></AppIconButton>
              </div>
              <Transition name="fx-disclosure">
                <div v-if="expanded.includes(section.knowledge_id)" class="range-points">
                  <p v-if="!sectionStats(section.knowledge_id).points.length">暂无作答观测</p>
                  <p v-else-if="purpose !== 'wrong_book' && sectionStats(section.knowledge_id).points.some(point => point.weak)"
                    class="range-point-hint">点击有明显薄弱学生的题型，可只练该题型并自动勾选薄弱生</p>
                  <template v-for="point in sectionStats(section.knowledge_id).points" :key="point.key">
                    <button v-if="purpose !== 'wrong_book' && point.weak" type="button" class="range-point-row"
                      :class="{ 'is-locked': lockedTargetKey === point.key }" :aria-pressed="lockedTargetKey === point.key"
                      @click="emit('focus-type', { key: point.key, sectionKey: section.knowledge_id, studentIds: point.weakStudentIds })">
                      <span>{{ point.label }}</span>
                      <small v-if="lockedTargetKey === point.key" class="range-point-lock">已锁定 · {{ point.weak }} 人</small>
                      <span v-else class="range-point-meta">
                        <small>明显薄弱 {{ point.weak }}<template v-if="point.unsteady"> · 还不稳 {{ point.unsteady }}</template></small>
                        <small class="range-point-action">选这 {{ point.weak }} 人单练 →</small>
                      </span>
                    </button>
                    <div v-else class="range-point-row">
                      <span>{{ point.label }}</span>
                      <small>明显薄弱 {{ point.weak }}<template v-if="point.unsteady"> · 还不稳 {{ point.unsteady }}</template></small>
                    </div>
                  </template>
                </div>
              </Transition>
            </div>
          </div>
        </Transition>
      </div>
    </TransitionGroup>
    <button v-if="unlearnedChapters.length" type="button" class="range-unlearned-fold app-disclosure app-disclosure--caret" :aria-expanded="unlearnedOpen" @click="unlearnedOpen = !unlearnedOpen">未学章节（{{ unlearnedChapters.length }}）</button>
  </div>
</template>
<style scoped>
.paper-block-title h3{margin:0;font:inherit}
.range-title-actions{margin-left:auto;display:flex;gap:var(--space-1)}
.range-legend-item{display:inline-flex;align-items:center;gap:4px;margin-right:var(--space-3)}
.range-legend-item i{width:9px;height:9px;border-radius:2px;flex:none}
.range-book-note,.range-stat-basis{margin:0 0 var(--space-2);font-size:var(--font-size-caption);color:var(--color-text-muted);line-height:1.6}
.range-book-note{color:var(--color-accent)}
.range-row{display:grid;grid-template-columns:minmax(0,1fr) 52px 92px 24px;align-items:center;gap:var(--space-2);min-height:var(--control-height-default);padding-block:var(--space-1);font-size:var(--font-size-dense)}
.range-row:has(.range-count.none){grid-template-columns:minmax(0,1fr) 52px 24px}
.range-row:has(.range-count.none) .range-tier-bar{display:none}
.range-row:hover{background:var(--color-bg-subtle)}
.range-stat-basis strong{color:var(--color-accent)}
.range-row-ch{font-weight:var(--font-weight-semibold)}
.range-row-label{display:flex;align-items:center;gap:var(--space-2);min-width:0;cursor:pointer}
.range-row-label>span{white-space:normal;line-height:var(--line-height-tight);overflow-wrap:anywhere}
.range-section{padding-left:var(--space-6)}
.range-tier-bar{display:flex;gap:1px;height:5px;min-width:20px;border-radius:3px;overflow:hidden;background:var(--color-bg-subtle)}
.range-tier-bar i{flex-basis:0}
.tier-weak{background:var(--color-danger)}.tier-unsteady{background:var(--color-warning)}.tier-stable{background:var(--color-success)}.tier-insufficient{background:var(--color-border-default)}
.range-count{font-size:var(--font-size-caption);color:var(--color-danger);text-align:right;white-space:nowrap}
.range-count.none{color:var(--color-text-muted)}
.range-caret[aria-expanded="true"] svg{transform:rotate(180deg)}
.range-points{margin:0 0 var(--space-2) var(--space-3);padding-left:var(--space-3);border-left:2px solid var(--color-border-subtle)}
.range-point-row {
  display: flex; width: 100%; align-items: center; justify-content: space-between; gap: var(--space-2);
  padding: 7px 8px; border: 0; border-left: 3px solid transparent; border-radius: var(--radius-sm);
  text-align: left; font: inherit; font-size: var(--font-size-dense); background: transparent; color: inherit;
}
.range-point-row > span:first-child { min-width: 0; overflow-wrap: anywhere; }
.range-point-row small { white-space: nowrap; font-variant-numeric: tabular-nums; }
.range-point-hint { padding: 4px 8px 6px; }
button.range-point-row { cursor: pointer; }
.range-point-meta { display: grid; flex: none; text-align: right; }
.range-point-meta small { grid-area: 1 / 1; }
.range-point-row .range-point-action { visibility: hidden; }
.range-point-row:is(:hover, :focus-visible) .range-point-meta small:first-child { visibility: hidden; }
.range-point-row:is(:hover, :focus-visible) .range-point-action { visibility: visible; }
button.range-point-row:is(:hover, :focus-visible) { background: var(--color-bg-subtle); }
button.range-point-row.is-locked {
  border-left-color: var(--color-accent); background: var(--color-bg-selected); color: var(--color-accent);
}
.range-points .range-point-row :is(.range-point-action, .range-point-lock) { color: var(--color-accent); font-weight: 600; }
.range-points small,.range-points p{color:var(--color-text-muted);font-size:var(--font-size-caption);margin:0}
.range-unlearned-label{font-size:var(--font-size-caption);font-weight:var(--font-weight-regular);color:var(--color-text-muted)}
.is-unlearned .range-row-label{color:var(--color-text-secondary)}
.range-unlearned-fold{display:flex;align-items:center;gap:var(--space-2);min-height:32px;border:0;background:transparent;color:var(--color-text-muted);font-size:var(--font-size-caption);cursor:pointer}
input{accent-color:var(--color-accent)}
</style>
