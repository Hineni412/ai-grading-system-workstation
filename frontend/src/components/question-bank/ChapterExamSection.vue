<script setup lang="ts">
import { computed, ref, watch, watchPostEffect } from 'vue'
import { ArrowUpRight, BookOpenText, BookmarkCheck, ChevronLeft, ChevronRight, Files, Maximize2 } from '@lucide/vue'
import type {
  ChapterExamCellColumn as Tier, ChapterExamSection, ChapterExamSkillRow as Skill,
  ChapterExamStageCells, QuestionBankListItem,
} from '../../api/question-bank'
import { coverageHint, evidenceFor, percent, positions, priority, sectionName, sectionNumber, skillIds,
  stageNames, stages, tierNames, tiers, type ExamEvidence, type ExamSubset } from './chapterExamData'
import { examTargetName, typicalCardsOf, typicalQuestionStages } from './chapterExamTypical'
import { weakShareOf, weakShareText } from './chapterExamWeak'
import { moveChoice } from './question-navigation'
import { useQuestionCardActions } from './useQuestionCardActions'
import QuestionCard from './QuestionCard.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionAnswerPreview from './QuestionAnswerPreview.vue'
import ChapterExamSegments from './ChapterExamSegments.vue'
import AppIconButton from '../design-system/AppIconButton.vue'

const props = defineProps<{
  section: ChapterExamSection
  skill?: Skill
  lesson: boolean
  visible: boolean
  evidence: ExamEvidence
  items: ReadonlyMap<number, QuestionBankListItem>
  itemStates: ReadonlyMap<number,'loading'|'missing'|'error'>
  cardRevision: number
}>()
const emit = defineEmits<{
  inspect: [key: string]
  cell: [subset: ExamSubset]
  select: [skill: Skill]
  readCard: [id: number]
  similar: [question: QuestionBankListItem]
  browse: [cardKey: string, tier: Tier]
  lesson: []
  library: []
  popular: []
}>()
const { isInBasket, toggleBasket, loadAnswer } = useQuestionCardActions()
const answer = ref<InstanceType<typeof QuestionAnswerPreview>>()
const skillList = ref<HTMLElement>()
const cardEl = ref<HTMLElement>()
const byNumber = ref(false)
type CellReading = { position: string; stage: string; count: number }
const overPosition = ref<CellReading>()
const focusedPosition = ref<CellReading>()
function readingOf(row: Skill, stage: keyof Skill['positions'], position: string): CellReading {
  return { position, stage: stageNames[stage], count: row.positions[stage][position]?.length ?? 0 }
}
const activePosition = computed(() => overPosition.value ?? focusedPosition.value)
watch([byNumber, () => props.section.id, () => props.visible], () => {
  overPosition.value = focusedPosition.value = undefined
})
const target = computed(() => props.section.skills.some(row => row.target_kind === 'type') ? '题型' : '关键步骤')
const cards = computed(() => typicalCardsOf(props.section))
const index = computed(() => cards.value.findIndex(c => c.row === props.skill))
const card = computed(() => cards.value[index.value])
const chosen = ref<Tier>()
const pick = computed(() => card.value?.row.typical.find(q => q.tier === chosen.value) ?? card.value?.row.typical[0])
const item = computed(() => pick.value && props.items.get(pick.value.question_id))
const source = computed(() => card.value && pick.value
  ? typicalQuestionStages(card.value.row,pick.value)[0] : undefined)
watch([() => props.section.id, () => props.skill?.key], () => { chosen.value = undefined })
watch(() => props.lesson, lesson => {
  if (lesson) cardEl.value?.focus({ preventScroll: true })
}, { flush: 'post' })
watch([() => pick.value?.question_id, () => props.cardRevision, () => props.visible], ([id]) => {
  if (id && props.visible) emit('readCard',id)
}, { immediate:true })
watchPostEffect(() => {
  if (!props.skill || !props.visible || !skillList.value) return
  const box = skillList.value
  const el = box.querySelector<HTMLElement>('.selected')
  if (el && (el.offsetTop < box.scrollTop || el.offsetTop + el.offsetHeight > box.scrollTop + box.clientHeight)) {
    box.scrollTop = Math.max(0,el.offsetTop - box.clientHeight / 2)
  }
})
const cardEvidence = computed(() => props.skill && props.evidence.state === 'ready'
  ? evidenceFor(props.skill, props.evidence) : undefined)
const peak = computed(() => Math.max(1, ...props.section.skills.map(s => s.total)))
const lines = computed(() => props.section.skills.map(row => {
  const counts = stages.flatMap(s => Object.values(row.positions[s]).map(ids => ids.length))
  const cells: ChapterExamStageCells = { basic:[], mid:[], hard:[] }
  for (const tier of tiers) cells[tier] = [...row.cells.midterm[tier], ...row.cells.final[tier]]
  const node = evidenceFor(row,props.evidence)
  const { share } = weakShareOf(node)
  return {
    row, cells, peak:Math.max(1,...counts), flag:priority(row,props.evidence),
    weak:share !== null && share >= 0 ? percent(Math.round(100*share)) : '—',
    picked:stages.some(stage => skillIds(row,stage).some(isInBasket)),
    hint:[examTargetName(row),row.home_section_label,row.definition,weakShareText(node)].filter(Boolean).join('\n'),
  }
}))
function step(offset: number) {
  const n = cards.value.length
  if (!n) return
  const entry = cards.value[index.value < 0 ? 0 : (index.value + offset + n) % n]
  if (entry) emit('select',entry.row)
}
function browse() {
  if (card.value && pick.value) emit('browse',card.value.cardKey,pick.value.tier)
}
function shortcut(e: KeyboardEvent) {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.isComposing
    || (e.target as HTMLElement)?.closest('input, select, textarea, [contenteditable], [role="dialog"]')) return
  const key = e.key.toLowerCase()
  if (props.lesson && (key === 'arrowleft' || key === 'arrowright')) step(key === 'arrowleft' ? -1 : 1)
  else if (key === 'a' || key === 'd') step(key === 'a' ? -1 : 1)
  else if (['1','2','3'].includes(key)) {
    const tier = tiers[Number(key)-1]
    if (card.value?.row.typical.some(q => q.tier===tier)) chosen.value=tier
  } else if (key==='r') answer.value?.show()
  else if (key==='b' && item.value && !e.repeat) void toggleBasket(item.value.id)
  else if (key==='enter' && !(e.target as HTMLElement).closest('button,a,summary')) browse()
  else return
  e.preventDefault()
}
</script>

<template>
  <div v-if="section.main_count" :class="['ce-grid','ce-detail',{lesson}]" @keydown="shortcut">
    <section class="ce-panel ce-skill">
      <div class="ce-head">
        <h2 v-if="lesson">本节{{ target }} <small>{{ section.skills.length }} 类</small></h2>
        <h2 v-else><span class="ce-tag">{{ sectionNumber(section) }}</span>{{ sectionName(section) }}</h2>
        <button v-if="lesson" class="ce-link" type="button" @click="emit('cell',{section})">{{ section.main_count }} 道真题 <ChevronRight :size="14" /></button>
        <div v-else class="app-segmented" role="group" aria-label="本节命题分布">
          <button type="button" :aria-pressed="!byNumber" @click="byNumber=false">{{ target }}难度</button>
          <button type="button" :aria-pressed="byNumber" @click="byNumber=true">常考题号</button>
        </div>
      </div>
      <div v-if="lesson" class="ce-rates" :title="coverageHint(section)">
        <button v-for="stage in stages" :key="stage" type="button" :disabled="!section.coverage[stage].questions"
          :title="'查看本节'+stageNames[stage]+'真题'" @click="emit('cell',{section,stage})">{{ stageNames[stage] }}
          <b :class="stage">{{ percent(section.coverage[stage].percent) }}</b> {{ section.coverage[stage].groups }}/{{ section.coverage[stage].of }} 组
        </button>
      </div>
      <div v-else class="ce-skill-note">
        <button class="ce-link" type="button" @click="emit('cell',{section})">本节 {{ section.main_count }} 道真题 <ChevronRight :size="14" /></button>
        <span v-if="byNumber && activePosition" class="ce-cell-reading">
          {{ activePosition.stage }} · {{ activePosition.position === '20+' ? '第 20 题及以后' : '第 ' + activePosition.position + ' 题' }} · {{ activePosition.count }} 道
        </span>
        <span v-else-if="byNumber">上排期中，下排期末，点击数字看题。</span>
        <span v-else-if="lines.some(line => line.flag)"><i class="ce-mark" /> 常考且薄弱　·　点色段看原题</span>
        <span v-else>按覆盖卷组数排序，点色段看原题。</span>
      </div>
      <div :class="['ce-skills',{numbered:byNumber && !lesson}]">
        <div class="ce-skill-row ce-labels app-choice-heading">
          <span>{{ target }}</span>
          <span v-if="lesson">卷组</span>
          <span v-else-if="!byNumber" class="ce-legend"><span v-for="t in tiers" :key="t"><i :class="t"/>{{ tierNames[t] }}</span></span>
          <div v-else class="ce-numbers"><span v-for="b in positions" :key="b" :class="{ 'ce-active-position': activePosition?.position === b }">{{ b }}</span></div>
          <span>{{ lesson ? '明显薄弱' : '题单' }}</span>
        </div>
        <div ref="skillList" class="ce-skill-list">
          <div v-for="line in lines" :key="line.row.key ?? 'unlinked'" class="ce-skill-row ce-row app-choice-mark" :class="{selected:line.row===skill}">
            <button type="button" class="ce-name" :title="line.hint" :aria-pressed="line.row===skill" @click="emit('select',line.row)">
              {{ examTargetName(line.row) }}
              <BookmarkCheck v-if="lesson && line.picked" :size="14" aria-label="组卷篮已选"/>
              <i v-if="line.flag" class="ce-mark" aria-label="优先讲" />
              <small v-if="lesson && !line.row.typical.length">暂无题卡</small>
            </button>
            <template v-if="lesson">
              <span>{{ line.row.unlinked ? '—' : line.row.group_count }}</span>
              <button v-if="line.row.key && line.weak !== '—'" type="button" class="ce-weak--action"
                :class="{flagged:line.flag}" title="查看薄弱学生、卡点与错题"
                @click="emit('inspect',line.row.key)">{{ line.weak }}</button>
              <span v-else :title="line.hint">{{ line.weak }}</span>
            </template>
            <template v-else>
              <ChapterExamSegments v-if="!byNumber" :cells="line.cells" :label="examTargetName(line.row)" :maximum="peak"
                @pick="emit('cell',{section,skill:line.row,tier:$event})" />
              <div v-else>
                <div v-for="stage in stages" :key="stage" class="ce-numbers" :class="stage">
                  <template v-for="b in positions" :key="b">
                    <button v-if="line.row.positions[stage][b]?.length" type="button"
                      :style="{'--power': .2 + .75 * line.row.positions[stage][b]!.length / line.peak}"
                      :class="{ 'ce-many': line.row.positions[stage][b]!.length > 9 }"
                      @mouseenter="overPosition = readingOf(line.row, stage, b)" @mouseleave="overPosition = undefined"
                      @focus="overPosition = undefined; focusedPosition = readingOf(line.row, stage, b)" @blur="focusedPosition = undefined"
                      :title="examTargetName(line.row)+' · '+stageNames[stage]+' · 第'+b+'题'+' · '+line.row.positions[stage][b]!.length+' 道'"
                      :aria-label="examTargetName(line.row)+' · '+stageNames[stage]+' · 第'+b+'题 '+line.row.positions[stage][b]!.length+'道'"
                      @click="emit('cell',{section,skill:line.row,stage,position:b})">{{ line.row.positions[stage][b]!.length }}</button>
                    <i v-else />
                  </template>
                </div>
              </div>
              <button type="button" class="ce-link" :aria-label="'查看'+examTargetName(line.row)+'真题'" @click="emit('cell',{section,skill:line.row})">{{ line.row.total }} 题</button>
            </template>
          </div>
        </div>
      </div>
      <div v-if="lesson" class="ce-foot"><span><i class="ce-mark" /> 优先讲</span><span><BookmarkCheck :size="14" /> 组卷篮已选</span></div>
    </section>
    <section ref="cardEl" class="ce-panel ce-card" tabindex="0" aria-label="典型题卡片" aria-keyshortcuts="A D 1 2 3 Enter R B">
      <div class="ce-head">
        <h2><BookOpenText :size="18" />典型题卡</h2>
        <button v-if="!lesson && skill?.key && cardEvidence?.evidence_student_count" type="button" class="ce-link ce-weak--action"
          @click="emit('inspect',skill.key)">薄弱学生与卡点<ChevronRight :size="14" /></button>
        <button v-if="skill" class="ce-link ce-peer" type="button" @click="emit('cell',{section,skill})">同{{ target }} {{ skill.total }} 题 <ChevronRight :size="14" /></button>
        <template v-if="cards.length">
          <AppIconButton :label="'上一'+target" size="compact" :icon="ChevronLeft" :disabled="cards.length===1 && !!card" @click="step(-1)" />
          <small>{{ index < 0 ? '–' : index+1 }} / {{ cards.length }}</small>
          <AppIconButton :label="'下一'+target" size="compact" :icon="ChevronRight" :disabled="cards.length===1 && !!card" @click="step(1)" />
        </template>
        <button v-if="!lesson" type="button" class="ce-prep" @click="emit('lesson')">本节备课 <ArrowUpRight :size="15" /></button>
        <AppIconButton v-else-if="card" label="放大浏览" size="compact" :icon="Maximize2" aria-haspopup="dialog" @click="browse" />
      </div>
      <template v-if="card && pick && skill">
        <div v-if="lesson" class="ce-evidence">
          本{{ target }}
          <span v-for="stage in stages" :key="stage">{{ stageNames[stage] }}
            <b :class="stage">{{ skill.stage_groups ? skill.stage_groups[stage]+'/'+section.coverage[stage].of+' 组' : skillIds(skill,stage).length+' 题' }}</b>
          </span>
          <button v-if="skill.key && cardEvidence?.evidence_student_count" type="button" class="ce-weak--action"
            title="查看薄弱学生、卡点与错题" @click="emit('inspect',skill.key)">明显薄弱 {{ weakShareText(cardEvidence) }}</button>
          <span v-else>明显薄弱 —</span>
        </div>
        <div class="ce-card-name">
          <h3 :title="pick.reason || skill.definition">{{ examTargetName(skill) }}</h3>
          <div class="app-segmented cep-tier-tabs" role="group" aria-label="典型题难度档" @keydown="moveChoice($event,'horizontal')">
            <button v-for="q in skill.typical" :key="q.question_id" type="button" :aria-pressed="q===pick"
              :title="q.reason" @click="chosen=q.tier">{{ tierNames[q.tier] }}</button>
          </div>
        </div>
        <template v-if="item">
          <div class="ce-source">
            <b v-if="source" :class="source">{{ stageNames[source] }}</b>
            <span :title="item.paper_title || undefined">{{ item.paper_title || '未命名试卷' }}</span>
            <span>第 {{ item.question_number || item.id }} 题</span>
            <small>同档 {{ pick.same_tier_count }} 题 / {{ pick.group_count }} 组</small>
          </div>
          <div class="ce-card-actions">
            <QuestionAnswerPreview ref="answer" :key="item.id" size="small" caption="答案" :title="'第 '+(item.question_number || item.id)+' 题'"
              :load-question="signal => loadAnswer(item!.id,signal)" />
            <AppIconButton label="相似题" caption="相似题" variant="secondary" :icon="Files" size="small" aria-haspopup="dialog" @click="emit('similar',item)" />
            <QuestionBasketButton size="small" :caption="isInBasket(item.id) ? '已入篮' : '入篮'" :pressed="isInBasket(item.id)" @click="toggleBasket(item.id)" />
            <button type="button" class="ce-link" @click="browse"><Maximize2 :size="15" /> 放大浏览</button>
          </div>
          <div :key="item.id" class="ce-stem"><QuestionCard :question="item" compact /></div>
          <div v-if="lesson" class="ce-shortcuts">A / D 切换{{ target }}　 1–3 切换难度　 R 查看答案　 B 加入或移出组卷篮</div>
        </template>
        <div v-else-if="itemStates.get(pick.question_id)==='error'" class="ce-blank">
          典型题暂时无法读取。<button class="ce-link" type="button" @click="emit('readCard',pick.question_id)">重试</button>
        </div>
        <div v-else class="ce-blank">{{ itemStates.get(pick.question_id)==='missing' ? '题面未收录。' : '正在读取典型题…' }}</div>
      </template>
      <div v-else class="ce-blank">
        <strong>{{ skill ? examTargetName(skill) : section.label }}</strong>暂未选出典型题
        <button v-if="skill" type="button" class="ce-link" @click="emit('cell',{section,skill})">查看 {{ skill.total }} 道原题</button>
        <button v-if="cards.length" type="button" class="ce-link" @click="step(1)">切到有题卡的{{ target }}</button>
        <button v-else type="button" class="ce-link" @click="emit('library')">查看全册题卡</button>
      </div>
    </section>
  </div>
  <div v-else class="ce-panel ce-blank">
    <strong>{{ section.label }}</strong>期中和期末样本中暂无本节主考题。
    <button type="button" class="ce-link" @click="emit('popular')">看本章最常考的小节</button>
  </div>
</template>
