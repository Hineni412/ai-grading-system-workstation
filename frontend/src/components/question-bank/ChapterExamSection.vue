<script setup lang="ts">
import { moveChoice } from './question-navigation'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { Files, Maximize2 } from '@lucide/vue'
import { computed, reactive, ref, shallowRef, watch, watchPostEffect } from 'vue'
import { useResizeObserver } from '@vueuse/core'

import type {
  ChapterExamCellColumn,
  ChapterExamSection,
  ChapterExamSkillRow,
  ChapterExamStage,
  ChapterExamStageStats,
  ChapterExamTypicalPick,
  QuestionBankListItem,
} from '../../api/question-bank'
import type { TrainingOverviewNode } from '../../api/training'
import { isWeakAndFrequent, weakShareOf, weakShareText } from './chapterExamWeak'
import { typicalCardsOf, typicalQuestionStages, type ChapterExamTypicalCard } from './chapterExamTypical'
import ChapterExamStageDots from './ChapterExamStageDots.vue'
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionCard from './QuestionCard.vue'
import { useQuestionCardActions } from './useQuestionCardActions'

const props = defineProps<{
  section: ChapterExamSection
  isCurrent: boolean
  stages: ChapterExamStageStats[]
  mastery: ReadonlyMap<string, TrainingOverviewNode>
  masteryState: 'idle' | 'loading' | 'ready' | 'error'
  items: ReadonlyMap<number, QuestionBankListItem>
  itemStates: ReadonlyMap<number, 'loading' | 'missing' | 'error'>
  cardRevision: number
}>()

const emit = defineEmits<{
  cell: [title: string, ids: number[]]
  readCard: [id: number]
  similar: [question: QuestionBankListItem]
  browse: [cardKey: string, tier: ChapterExamCellColumn]
}>()

const { isInBasket, toggleBasket, loadAnswer } = useQuestionCardActions()

const TIERS: { key: ChapterExamCellColumn; label: string }[] = [
  { key: 'basic', label: '基础' },
  { key: 'mid', label: '中档' },
  { key: 'hard', label: '提高' },
]

const POS_BUCKETS = [...Array.from({ length: 19 }, (_, index) => String(index + 1)), '20+']
const POS_STAGES: ChapterExamStage[] = ['midterm', 'final']
const POS_BANDS = [
  { label: '第1—8题', start: 0, span: 8 },
  { label: '第9—13题', start: 8, span: 5 },
  { label: '第14题起', start: 13, span: 7 },
]

const stageInfo = computed(
  () => Object.fromEntries(props.stages.map(row => [row.stage, row])) as Record<ChapterExamStage, ChapterExamStageStats>,
)

const stageSample = computed(() => POS_STAGES
  .map(stage => `${stageLabel(stage)} ${stageInfo.value[stage]?.group_count ?? 0} 组`)
  .join(' · '))

const targetLabel = computed(() => props.section.skills.some(row => row.target_kind === 'type') ? '题型' : '关键步骤')

function stageLabel(stage: ChapterExamStage): string {
  return stageInfo.value[stage]?.label ?? stage
}

function skillName(skill: ChapterExamSkillRow): string {
  return skill.name.replace(/^(题型|技能)[·：:]\s*/, '')
}

function tierLabel(tier: ChapterExamCellColumn): string {
  return TIERS.find(row => row.key === tier)?.label ?? tier
}

/* D 怎么考：行内堆叠条，期中＋期末合并，分段＝难度档 */
function cellIds(skill: ChapterExamSkillRow, tier: ChapterExamCellColumn): number[] {
  return [...new Set([...skill.cells.midterm[tier], ...skill.cells.final[tier]])]
}

const barMax = computed(() => Math.max(1, ...props.section.skills.map(skill => skill.total)))

function barWidth(skill: ChapterExamSkillRow): string {
  return `${Math.max(2, (skill.total / barMax.value) * 100)}%`
}

function skillTiers(skill: ChapterExamSkillRow): ChapterExamCellColumn[] {
  return TIERS.map(tier => tier.key).filter(tier => cellIds(skill, tier).length > 0)
}

function stageBuckets(skill: ChapterExamSkillRow, stage: ChapterExamStage): string[] {
  return POS_BUCKETS.filter(bucket => (skill.positions[stage]?.[bucket]?.length ?? 0) > 0)
}

function bucketIndex(bucket: string): number {
  return POS_BUCKETS.indexOf(bucket)
}

function segmentAria(skill: ChapterExamSkillRow, tier: ChapterExamCellColumn): string {
  const mid = skill.cells.midterm[tier].length
  const fin = skill.cells.final[tier].length
  return `${skillName(skill)} · ${tierLabel(tier)} ${mid + fin} 题（期中 ${mid} ＋ 期末 ${fin}）`
}

function openCell(skill: ChapterExamSkillRow, tier: ChapterExamCellColumn): void {
  const ids = cellIds(skill, tier)
  if (!ids.length) return
  emit('cell', `${props.section.label} · ${skillName(skill)} · ${tierLabel(tier)} · 期中＋期末`, ids)
}

/* 本班明显薄弱：分母剔除证据不足 */
function masteryNode(skill: ChapterExamSkillRow): TrainingOverviewNode | undefined {
  return skill.key ? props.mastery.get(skill.key) : undefined
}

function weakText(skill: ChapterExamSkillRow): string {
  if (props.masteryState === 'error') return '学情暂不可用'
  if (props.masteryState !== 'ready') return '…'
  return weakShareText(masteryNode(skill))
}

function hasWeakBar(skill: ChapterExamSkillRow): boolean {
  const { share } = weakShareOf(masteryNode(skill))
  return share !== null && share >= 0
}

function weakWidth(skill: ChapterExamSkillRow): string {
  const { share } = weakShareOf(masteryNode(skill))
  return share === null || share < 0 ? '0%' : `${Math.round(share * 100)}%`
}

function isWeakPick(skill: ChapterExamSkillRow): boolean {
  return props.masteryState === 'ready' && isWeakAndFrequent(skill.total, masteryNode(skill))
}

/* E 落在第几题：气泡带，期中在上、期末在下 */
const posMax = computed(() => {
  let max = 0
  for (const skill of props.section.skills) {
    for (const stage of POS_STAGES) {
      for (const bucket of POS_BUCKETS) {
        max = Math.max(max, skill.positions[stage]?.[bucket]?.length ?? 0)
      }
    }
  }
  return max
})

function bubbleSize(count: number): string {
  if (!count || !posMax.value) return '0px'
  return `${Math.round(8 + Math.sqrt(count / posMax.value) * 12)}px`
}

function bucketPlace(bucket: string): string {
  return bucket === '20+' ? '第20题及以后' : `第${bucket}题`
}

function openPosition(skill: ChapterExamSkillRow, stage: ChapterExamStage, bucket: string): void {
  const ids = skill.positions[stage]?.[bucket] ?? []
  if (!ids.length) return
  emit('cell', `${props.section.label} · ${skillName(skill)} · ${bucketPlace(bucket)} · ${stageLabel(stage)}`, ids)
}

function positionAria(skill: ChapterExamSkillRow, stage: ChapterExamStage, bucket: string): string {
  const count = skill.positions[stage]?.[bucket]?.length ?? 0
  return `${skillName(skill)} · ${stageLabel(stage)} · ${bucketPlace(bucket)} · ${count} 题`
}

/* F 典型题：一型一卡，卡内按难度档切换；与放大浏览共用卡片次序。 */
const typicalCards = computed<ChapterExamTypicalCard[]>(() => typicalCardsOf(props.section))

const pickIndex = reactive<Record<string, number>>({})
const shownCardKeys = reactive(new Set<string>())

function currentPick(card: ChapterExamTypicalCard): ChapterExamTypicalPick {
  const index = Math.min(pickIndex[card.key] ?? 0, card.row.typical.length - 1)
  return card.row.typical[index] ?? card.row.typical[0]!
}

function currentItem(card: ChapterExamTypicalCard): QuestionBankListItem | undefined {
  if (!shownCardKeys.has(card.key)) return undefined
  return props.items.get(currentPick(card).question_id)
}

function selectPick(card: ChapterExamTypicalCard, index: number): void {
  pickIndex[card.key] = index
  emit('readCard', currentPick(card).question_id)
}

function openFull(card: ChapterExamTypicalCard): void {
  emit('browse', card.cardKey, currentPick(card).tier)
}

const track = ref<HTMLElement | null>(null)
const activeCard = ref(0)
const visibleCards = shallowRef<ChapterExamTypicalCard[]>([])

function readVisibleCards(): void {
  const el = track.value
  if (!el) {
    visibleCards.value = []
    return
  }
  const { left, right } = el.getBoundingClientRect()
  const cards: ChapterExamTypicalCard[] = []
  for (const [index, card] of typicalCards.value.entries()) {
    const bounds = el.children.item(index)?.getBoundingClientRect()
    if (bounds && bounds.right > left && bounds.left < right) {
      cards.push(card)
      shownCardKeys.add(card.key)
      emit('readCard', currentPick(card).question_id)
    }
  }
  visibleCards.value = cards
}

watch([track, typicalCards, () => props.cardRevision], readVisibleCards, { flush: 'post' })
useResizeObserver(track, readVisibleCards)

watchPostEffect(onCleanup => {
  if (!props.isCurrent || !visibleCards.value.length) return
  const visibleSettled = visibleCards.value.every(card => {
    const id = currentPick(card).question_id
    const state = props.itemStates.get(id)
    return props.items.has(id) || state === 'missing' || state === 'error'
  })
  if (!visibleSettled) return

  const remainingIds = typicalCards.value.map(card => currentPick(card).question_id)
    .filter(id => !props.items.has(id) && !props.itemStates.has(id))
  if (!remainingIds.length) return

  // 先让可见题卡完成一帧绘制，再发送后台批次。
  let backgroundFrame: number | undefined
  const firstFrame = requestAnimationFrame(() => {
    backgroundFrame = requestAnimationFrame(() => {
      for (const id of remainingIds) emit('readCard', id)
    })
  })
  onCleanup(() => {
    cancelAnimationFrame(firstFrame)
    if (backgroundFrame !== undefined) cancelAnimationFrame(backgroundFrame)
  })
})

function scrollToCard(index: number): void {
  const el = track.value
  const card = el?.children.item(index)
  if (!el || !(card instanceof HTMLElement)) return
  // 只滚动题卡轨道。scrollIntoView 也会移动外层报告的纵向滚动条。
  el.scrollLeft = card.offsetLeft
  activeCard.value = index
}

function onTrackScroll(): void {
  const el = track.value
  if (!el) return
  const second = el.children.item(1) as HTMLElement | null
  activeCard.value = second?.offsetLeft
    ? Math.min(typicalCards.value.length - 1, Math.round(el.scrollLeft / second.offsetLeft))
    : 0
  readVisibleCards()
}

const TIER_DIGITS: Record<string, ChapterExamCellColumn> = { '1': 'basic', '2': 'mid', '3': 'hard' }

function onTypicalKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return
  const target = event.target as HTMLElement | null
  if (target?.closest('input, textarea, select, [contenteditable]')) return
  const key = event.key.toLowerCase()
  const card = typicalCards.value[activeCard.value]
  if (!card) return
  if (key === 'a' || key === 'd') {
    event.preventDefault()
    const next = activeCard.value + (key === 'a' ? -1 : 1)
    if (next < 0 || next >= typicalCards.value.length) return
    track.value?.focus({ preventScroll: true })
    scrollToCard(next)
  } else if (target === track.value && (key === 'enter' || key === ' ')) {
    event.preventDefault()
    openFull(card)
  } else {
    const tier = TIER_DIGITS[key]
    const index = card.row.typical.findIndex(pick => pick.tier === tier)
    if (index >= 0) {
      event.preventDefault()
      selectPick(card, index)
    }
  }
}
</script>

<template>
  <section class="cep-block cep-card" :aria-labelledby="`cep-structure-${section.id}`">
    <header class="cep-card-head">
      <h4 :id="`cep-structure-${section.id}`" class="cep-block-title">命题结构</h4>
      <p class="cep-card-sub">本册题库样本 · {{ stageSample }}</p>
    </header>

    <div class="cep-subchart">
      <div class="cep-card-title">
        <h5 class="cep-subchart-title">怎么考 <small>期中＋期末 · 条长＝主考题数</small></h5>
        <AppHelpTooltip label="命题结构分档口径">
          <p>每行合计期中和期末的主考题数，分段只包含已分档的题。{{ targetLabel === '题型' ? '每道整题只按当前主题型统计。' : `每道整题只计入一个主要${targetLabel}（判定点关联最多者）。` }}点击分段查看题单。</p>
          <p>主考至少 3 题且明显薄弱占比达到 30% 时标为「常考且薄弱」。占比的分母仅含有作答证据的学生。</p>
        </AppHelpTooltip>
      </div>
      <div class="cep-how">
        <div v-for="skill in section.skills" :key="skill.key ?? 'unlinked'" class="cep-how-row">
          <div class="cep-how-label">
            <span class="cep-skill-title">{{ skillName(skill) }}</span>
            <small>{{ skill.total }} 题</small>
            <small v-if="skill.home_section_label">（属 {{ skill.home_section_label }}）</small>
            <details v-if="skill.definition" class="cep-skill-definition">
              <summary :aria-label="`展开${targetLabel}定义`" />
              <p>{{ skill.definition }}</p>
            </details>
            <span v-if="isWeakPick(skill)" class="cep-badge-warn">常考且薄弱</span>
          </div>
          <div class="cep-how-track">
            <div class="cep-how-bar" :style="{ width: barWidth(skill) }">
              <button
                v-for="tier in skillTiers(skill)"
                :key="tier"
                type="button"
                class="cep-seg"
                :class="`is-${tier}`"
                :style="{ flexGrow: cellIds(skill, tier).length }"
                :title="segmentAria(skill, tier)"
                :aria-label="segmentAria(skill, tier)"
                @click="openCell(skill, tier)"
              ><span class="cep-seg-n">{{ cellIds(skill, tier).length }}</span></button>
            </div>
          </div>
          <div class="cep-how-weak">
            <span v-if="masteryState === 'ready' && hasWeakBar(skill)" class="cep-mastery-bar"><i :style="{ width: weakWidth(skill) }" /></span>
            <span class="cep-weak-text">{{ weakText(skill) }}</span>
          </div>
        </div>
      </div>
      <p class="cep-legend">
        <span><i class="is-basic" />基础 1–3.9</span>
        <span><i class="is-mid" />中档 4–6.9</span>
        <span><i class="is-hard" />提高 7–10</span>
      </p>
    </div>

    <div class="cep-subchart">
      <div class="cep-card-title">
        <h5 class="cep-subchart-title">落在第几题 <small>期中在上 · 期末在下</small></h5>
        <AppHelpTooltip label="题号分布口径">
          <p>横轴表示试卷上的题号。20+ 合并第 20 题及以后。空位表示样本未出现。横轴分段仅供找题，题型以题目标注为准。</p>
          <p>气泡越大，题数越多。点击气泡查看对应题目。</p>
        </AppHelpTooltip>
      </div>
      <div class="cep-pos">
        <div class="cep-pos-bandrow" aria-hidden="true">
          <span class="cep-pos-bandcell" />
          <span class="cep-pos-bandflex">
            <span
              v-for="band in POS_BANDS"
              :key="band.label"
              class="cep-pos-bandlabel"
              :style="{ width: `${(band.span / POS_BUCKETS.length) * 100}%` }"
            >{{ band.label }}</span>
          </span>
        </div>
        <div v-for="skill in section.skills" :key="skill.key ?? 'unlinked'" class="cep-pos-row">
          <div class="cep-pos-label">{{ skillName(skill) }}</div>
          <div class="cep-pos-track">
            <span
              v-for="band in POS_BANDS"
              :key="band.label"
              class="cep-pos-band"
              aria-hidden="true"
              :style="{ left: `${(band.start / POS_BUCKETS.length) * 100}%`, width: `${(band.span / POS_BUCKETS.length) * 100}%` }"
            />
            <span class="cep-pos-center" aria-hidden="true" />
            <template v-for="stage in POS_STAGES" :key="stage">
              <button
                v-for="bucket in stageBuckets(skill, stage)"
                :key="`${stage}-${bucket}`"
                type="button"
                class="cep-pos-dot"
                :class="`is-${stage}`"
                :style="{
                  left: `${((bucketIndex(bucket) + 0.5) / POS_BUCKETS.length) * 100}%`,
                  width: bubbleSize(skill.positions[stage]?.[bucket]?.length ?? 0),
                  height: bubbleSize(skill.positions[stage]?.[bucket]?.length ?? 0),
                }"
                :title="positionAria(skill, stage, bucket)"
                :aria-label="positionAria(skill, stage, bucket)"
                @click="openPosition(skill, stage, bucket)"
              />
            </template>
          </div>
        </div>
        <div class="cep-pos-axisrow" aria-hidden="true">
          <span class="cep-pos-bandcell" />
          <span v-for="bucket in POS_BUCKETS" :key="bucket" class="cep-pos-axiscell">{{ bucket }}</span>
        </div>
      </div>
    </div>
  </section>

  <section v-if="typicalCards.length" class="cep-typical" :aria-labelledby="`cep-typical-${section.id}`" @keydown="onTypicalKeydown">
    <header class="cep-car-head">
      <h4 :id="`cep-typical-${section.id}`" class="cep-typical-title">典型题</h4>
      <span class="cep-car-count">{{ activeCard + 1 }} / {{ typicalCards.length }}</span>
      <div v-if="typicalCards.length > 1" class="cep-car-dots" role="group" aria-label="选择典型题卡片" @keydown="moveChoice($event, 'horizontal')">
        <button
          v-for="(card, index) in typicalCards"
          :key="card.key"
          type="button"
          :aria-current="index === activeCard ? 'true' : undefined"
          :aria-label="`第 ${index + 1} 卡：${skillName(card.row)}`"
          @click="scrollToCard(index)"
        />
      </div>
      <p :id="`cep-car-hint-${section.id}`" class="cep-key-hints cep-car-hint">
        <span><kbd>A</kbd> <kbd>D</kbd> 切换{{ targetLabel }}</span>
        <span><kbd>1–3</kbd> 切换难度</span>
        <span><kbd>Enter</kbd> 放大浏览</span>
      </p>
    </header>
    <div
      ref="track"
      class="cep-car-track"
      role="group"
      tabindex="0"
      aria-label="典型题卡片"
      aria-keyshortcuts="A D 1 2 3 Enter"
      :aria-describedby="`cep-car-hint-${section.id}`"
      @scrollend="onTrackScroll"
    >
      <article v-for="card in typicalCards" :key="card.key" class="cep-qcard">
        <header class="cep-qcard-head">
          <div class="cep-qcard-meta">
            <div class="cep-qcard-title">
              <ChapterExamStageDots :stages="card.stages" />
              <h5 class="cep-qcard-name" :title="skillName(card.row) + ' · ' + (currentPick(card).reason || `本节第${card.rank}常考`)">{{ skillName(card.row) }}</h5>
            </div>
            <div v-if="currentItem(card)" class="cep-qcard-source">
              <ChapterExamStageDots :stages="typicalQuestionStages(card.row, currentPick(card))" source />
              <span :title="currentItem(card)?.paper_title || undefined">{{ currentItem(card)?.paper_title || '未命名试卷' }}</span>
            </div>
          </div>
          <div class="cep-qcard-actions">
            <div class="app-segmented cep-tier-tabs" role="group" :aria-label="`${skillName(card.row)}难度档`" @keydown="moveChoice($event, 'horizontal')">
              <button
                v-for="(pick, index) in card.row.typical"
                :key="pick.question_id"
                type="button"
                :class="`is-${pick.tier}`"
                :aria-pressed="currentPick(card) === pick"
                @click="selectPick(card, index)"
              >{{ tierLabel(pick.tier) }}</button>
            </div>
            <template v-if="currentItem(card)">
              <AppIconButton label="相似题" :icon="Files" size="compact" aria-haspopup="dialog"
                @click="emit('similar', currentItem(card)!)" />
              <QuestionAnswerPreview
                :key="currentPick(card).question_id"
                label="答案"
                size="compact"
                :title="`第 ${currentItem(card)!.question_number || currentPick(card).question_id} 题`"
                :load-question="signal => loadAnswer(currentPick(card).question_id, signal)"
              />
              <QuestionBasketButton
                size="compact"
                :pressed="isInBasket(currentPick(card).question_id)"
                @click="toggleBasket(currentPick(card).question_id)"
              />
            </template>
            <AppIconButton label="放大浏览" :icon="Maximize2" size="compact" aria-haspopup="dialog" @click="openFull(card)" />
          </div>
        </header>
        <div class="cep-qcard-body">
          <QuestionCard v-if="currentItem(card)" :question="currentItem(card)!" compact />
          <p v-else-if="itemStates.get(currentPick(card).question_id) === 'error'" class="cep-note">
            典型题暂时无法读取。<AppButton variant="secondary" size="small" type="button" class="cep-inline-link" @click="emit('readCard', currentPick(card).question_id)">重试</AppButton>
          </p>
          <p v-else-if="itemStates.get(currentPick(card).question_id) === 'missing'" class="cep-note">题面未收录。</p>
          <p v-else class="cep-note">正在读取典型题…</p>
        </div>
      </article>
    </div>
  </section>
</template>
