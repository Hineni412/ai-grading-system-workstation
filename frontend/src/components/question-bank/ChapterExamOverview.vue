<script setup lang="ts">
import { computed, ref, watch, watchPostEffect } from 'vue'
import { ArrowDown, ChevronsUpDown, ChevronRight, Target, TrendingDown, TrendingUp } from '@lucide/vue'
import type {
  ChapterExamChapter as Chapter, ChapterExamSection as Section, ChapterExamSkillRow as Skill,
  ChapterExamProfile, ChapterExamStage as Stage,
} from '../../api/question-bank'
import { chapterName, chapterPriorities, chapterTotal, coverageHint, difference, percent, sectionName,
  sectionNumber, signed, skillIds, stageNames, stages, tiers, tierNames, type ExamEvidence, type ExamSubset } from './chapterExamData'
import { examTargetName } from './chapterExamTypical'
import { moveChoice } from './question-navigation'
import ChapterExamSegments from './ChapterExamSegments.vue'

const props = defineProps<{
  profile: ChapterExamProfile
  chapter: Chapter
  section?: Section
  skill?: Skill
  evidence: ExamEvidence
  visible: boolean
}>()
const emit = defineEmits<{
  inspect: [key: string]
  chapter: [chapter: Chapter]
  select: [section: Section, skill?: Skill]
  cell: [subset: ExamSubset]
  guide: []
}>()
const metric = ref<'average' | 'coverage' | 'hard'>('average')
const structure = ref(false)
const zeros = ref(false)
const showAll = ref(false)
const byWeak = ref(false)
const list = ref<HTMLElement>()
const sectionList = ref<HTMLElement>()
const ribbon = ref<HTMLElement>()
const sections = computed(() => props.chapter.sections.filter(s => s.main_count))
const empty = computed(() => props.chapter.sections.filter(s => !s.main_count))
const change = computed(() => sections.value.filter(s => difference(s) !== null)
  .sort((a, b) => Math.abs(difference(b)!) - Math.abs(difference(a)!))[0])
function groups(stage: Stage) {
  return props.profile.stages.find(row => row.stage === stage)?.group_count ?? 0
}
function value(chapter: Chapter, stage: Stage) {
  const n = groups(stage)
  if (!n) return null
  const amount = chapter.totals[stage].main
  if (metric.value === 'average') return amount / n
  if (metric.value === 'hard') return amount ? Math.round(100 * chapter.difficulty[stage].hard / amount) : null
  return chapter.stage_groups ? Math.round(100 * chapter.stage_groups[stage] / n) : null
}
function format(chapter: Chapter, stage: Stage) {
  const n = value(chapter, stage)
  return metric.value === 'average' ? n?.toFixed(2) ?? '—' : percent(n)
}
const maximum = computed(() => metric.value === 'average'
  ? Math.max(1, ...props.profile.chapters.flatMap(ch => stages.map(s => value(ch, s) ?? 0))) : 100)
function average(s: Section, stage: Stage) {
  return s.coverage[stage].questions / (s.coverage[stage].of || 1)
}
const peak = computed(() => Math.max(0, ...sections.value.flatMap(s => stages.map(stage => average(s, stage)))))
const rows = computed(() => chapterPriorities(props.chapter, props.evidence))
const hasEvidence = computed(() => rows.value.some(row => row.denominator > 0))
const priorities = computed(() => rows.value.filter(z => z.flagged))
const shown = computed(() => [...(showAll.value || !hasEvidence.value ? rows.value : priorities.value)]
  .sort((a, b) => (byWeak.value && hasEvidence.value ? (b.share ?? -1) - (a.share ?? -1) : 0)
    || (b.groups ?? -1) - (a.groups ?? -1) || b.total - a.total))
const target = computed(() => rows.value.some(x => x.row.target_kind === 'type') ? '题型' : '关键步骤')
const title = computed(() => (!hasEvidence.value ? '本章常考' : showAll.value ? '本章全部' : '本章优先讲') + target.value)
function stageTotal(entry: typeof rows.value[number], stage: Stage) {
  return entry.sections.reduce((sum, section) => {
    const skill = section.skills.find(s => s.key === entry.row.key)
    return sum + (skill ? skillIds(skill, stage).length : 0)
  }, 0)
}
function order(weak: boolean) {
  byWeak.value = weak
  if (list.value) list.value.scrollTop = 0
}
watch(() => props.chapter.id, () => {
  showAll.value = false
  zeros.value = false
  order(byWeak.value)
})
watchPostEffect(() => {
  if (!props.visible || !props.chapter.id) return
  const bar = ribbon.value?.querySelector<HTMLElement>('[aria-current="true"]')
  if (bar && ribbon.value && ribbon.value.scrollWidth > ribbon.value.clientWidth) {
    ribbon.value.scrollLeft = bar.offsetLeft - (ribbon.value.clientWidth - bar.offsetWidth) / 2
  }
})
function reveal(box?: HTMLElement) {
  const active = box?.querySelector<HTMLElement>('.selected')
  if (active && box && (active.offsetTop < box.scrollTop || active.offsetTop + active.offsetHeight > box.scrollTop + box.clientHeight)) {
    box.scrollTop = Math.max(0, active.offsetTop - box.clientHeight / 2)
  }
}
watchPostEffect(() => {
  if (!props.visible) return
  if (props.section) reveal(sectionList.value)
  if (props.skill) reveal(list.value)
})
</script>

<template>
  <div class="ce-panel ce-ribbon">
    <label>全册对比
      <select v-model="metric" aria-label="章节统计指标">
        <option value="average">每组题量</option>
        <option v-if="profile.chapters.every(c => c.stage_groups)" value="coverage">出卷率</option>
        <option value="hard">提高题占比</option>
      </select>
    </label>
    <nav ref="ribbon" aria-label="教材章节" @keydown="moveChoice($event, 'horizontal')">
      <button v-for="(c,i) in profile.chapters" :key="c.id" type="button" :aria-current="c.id === chapter.id"
        :title="c.label + ' · 主考 ' + chapterTotal(c) + ' 题'" @click="emit('chapter',c)">
        <strong><small>{{ i + 1 }}</small>{{ chapterName(c) }}</strong>
        <span v-for="stage in stages" :key="stage" :class="['ce-pair',stage]">
          <span class="sr-only">{{ stageNames[stage] }}</span>
          <i><i :style="{width: (value(c,stage) ?? 0) / maximum * 100 + '%'}" /></i><b>{{ format(c,stage) }}</b>
        </span>
      </button>
    </nav>
  </div>
  <div class="ce-grid ce-overview">
    <section class="ce-panel ce-focus">
      <div class="ce-head">
        <h2><span class="ce-tag">{{ chapter.label.split(/\s/)[0] }}</span>{{ chapterName(chapter) }}<small>{{ chapterTotal(chapter) }} 题</small></h2>
        <div class="app-segmented" role="group" aria-label="小节统计">
          <button type="button" :aria-pressed="!structure" @click="structure=false">出卷率</button>
          <button type="button" :aria-pressed="structure" @click="structure=true">难度结构</button>
        </div>
      </div>
      <div :class="['ce-focus-cols','ce-labels','app-choice-heading',{mixed:structure}]">
        <span>小节</span>
        <span v-if="structure" class="ce-legend"><span v-for="t in tiers" :key="t"><i :class="t" />{{ tierNames[t] }}</span></span>
        <span v-else class="ce-legend">出卷率<span v-for="stage in stages" :key="stage"><i :class="stage" />{{ stageNames[stage] }}</span></span>
        <span>{{ structure ? '题单' : '变化' }}<small v-if="!structure">（百分点）</small></span>
      </div>
      <div ref="sectionList" class="ce-focus-rows">
        <template v-for="s in sections" :key="s.id">
          <button v-if="!structure" class="ce-focus-cols ce-row app-choice-mark" :class="{selected:s.id===section?.id}"
            type="button" :aria-pressed="s.id===section?.id" :title="coverageHint(s)" @click="emit('select',s)">
            <span class="ce-select"><b>{{ sectionNumber(s) }}</b>{{ sectionName(s) }}</span>
            <span class="ce-bars">
              <span v-for="stage in stages" :key="stage" :class="['ce-pair',stage]">
                <span class="sr-only">{{ stageNames[stage] }}</span>
                <i><i :style="{width:(s.coverage[stage].percent ?? 0)+'%'}" /></i><b>{{ percent(s.coverage[stage].percent) }}</b>
              </span>
            </span>
            <span :class="['ce-delta',{up:(difference(s) ?? 0)>0,down:(difference(s) ?? 0)<0}]">{{ signed(difference(s)) }}</span>
          </button>
          <div v-else class="ce-focus-cols ce-row mixed app-choice-mark" :class="{selected:s.id===section?.id}">
            <button class="ce-select" type="button" :aria-pressed="s.id===section?.id" :title="coverageHint(s)" @click="emit('select',s)">
              <b>{{ sectionNumber(s) }}</b>{{ sectionName(s) }}
            </button>
            <div>
              <div v-for="stage in stages" :key="stage" class="ce-mix">
                <span :class="stage">{{ stageNames[stage] }}</span>
                <ChapterExamSegments :cells="s.overview[stage]" :maximum="peak * groups(stage)" :label="s.label+' · '+stageNames[stage]"
                  @pick="emit('cell',{section:s,stage,tier:$event})" />
                <b>{{ groups(stage) ? average(s,stage).toFixed(2) : '—' }}</b>
              </div>
            </div>
            <button class="ce-link" type="button" @click="emit('cell',{section:s})">{{ s.main_count }} 题</button>
          </div>
        </template>
      </div>
      <div class="ce-foot">
        <span v-if="structure">条长表示每组题量，色块内是题数。点色块看题。</span>
        <button v-else-if="change && difference(change)" class="ce-link" type="button" @click="emit('select',change)">
          <component :is="difference(change)! > 0 ? TrendingUp : TrendingDown" :size="15" />
          {{ sectionNumber(change) }} 出卷率变化最大，期末{{ difference(change)! > 0 ? '高' : '低' }} {{ Math.abs(difference(change)!) }} 个百分点
        </button>
        <span v-else>{{ change ? '本章各节出卷率持平' : '暂无两阶段可比样本' }}</span>
        <button v-if="empty.length" type="button" :aria-expanded="zeros" @click="zeros=!zeros">{{ empty.length }} 节暂无主考题</button>
      </div>
      <div v-if="zeros || section?.main_count === 0" class="ce-zero">
        <button v-for="s in empty" :key="s.id" type="button" class="ce-link" @click="emit('select',s)">{{ s.label }}</button>
      </div>
    </section>
    <section class="ce-panel ce-priority">
      <div class="ce-head">
        <h2><Target :size="18" />{{ title }}<small>{{ shown.length }} 类</small></h2>
        <slot />
      </div>
      <div class="ce-rank ce-labels app-choice-heading">
        <span>小节 · {{ target }}</span><span>主考题</span>
        <button type="button" :aria-pressed="!byWeak || !hasEvidence" @click="order(false)">卷组<component :is="hasEvidence && byWeak ? ChevronsUpDown : ArrowDown" :size="13" /></button>
        <button v-if="hasEvidence" type="button" :aria-pressed="byWeak" @click="order(true)">明显薄弱占比<component :is="byWeak ? ArrowDown : ChevronsUpDown" :size="13" /></button>
        <span v-else>期中 / 期末题数</span>
      </div>
      <div v-if="shown.length" ref="list" class="ce-ranks">
        <div v-for="z in shown" :key="z.key" class="ce-rank ce-row app-choice-mark"
          :class="{selected:z.row.key===skill?.key && z.sections.includes(section!), flagged:z.flagged}"
          :title="examTargetName(z.row) + (z.sections.length>1?' · 跨节去重，定位到覆盖卷组最多的小节':'')">
          <button type="button" class="ce-select" @click="emit('select',z.section,z.row)">
            <b>{{ z.sections.map(sectionNumber).join('/') }}</b>{{ examTargetName(z.row) }}
          </button>
          <span>{{ z.total }}</span><span>{{ z.groups ?? '—' }}</span>
          <span v-if="!hasEvidence"><b class="midterm">{{ stageTotal(z,'midterm') }}</b> / <b class="final">{{ stageTotal(z,'final') }}</b></span>
          <button v-else-if="z.share !== null && z.share >= 0 && z.row.key" type="button" class="ce-weak ce-weak--action"
            title="查看薄弱学生、卡点与错题" @click="emit('inspect', z.row.key)">
            <i><i :style="{width:z.share*100+'%'}" /></i><b>{{ Math.round(z.share*100) }}%</b><small>{{ z.weak }}/{{ z.denominator }} 人</small>
          </button>
          <small v-else>{{ z.share === null ? '无证据' : '证据不足' }}</small>
        </div>
      </div>
      <div v-else class="ce-blank">{{ !rows.length ? '本章暂无主考题' : '暂无同时满足两项条件的内容' }}
        <button v-if="rows.length" type="button" class="ce-link" @click="showAll=true">查看全部{{ target }} <ChevronRight :size="14" /></button>
      </div>
      <div class="ce-foot">
        <button v-if="hasEvidence" type="button" title="查看统计口径" @click="emit('guide')">主考 ≥ 3 题，明显薄弱 ≥ 30%</button>
        <span v-else>{{ evidence.state==='loading' ? '正在读取学情' : evidence.state==='error' ? '学情暂时无法读取' : '本章学情证据不足' }}，按卷组数排序。</span>
        <button v-if="hasEvidence && shown.length" type="button" class="ce-link" @click="showAll=!showAll;order(byWeak)">
          {{ showAll ? '只看优先讲' : '全部 '+rows.length+' 类' }}<ChevronRight :size="14" />
        </button>
      </div>
    </section>
  </div>
</template>
