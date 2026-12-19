<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ArrowRight, ChevronDown, ChevronRight, Pause, Play } from '@lucide/vue'
import type { ReviewQuestionSummary } from '../../api/review'
import type { SessionSummary } from '../../api/sessions'
import type { WorkbenchOverview } from '../../api/workbench'
import { formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import type { StepProgressStep } from '../design-system/StepProgress.vue'
import { examHasResults, type TodoRow } from './workbench-home'
import { questionLabel, type BannerPosition, type ExamReport, type Cause } from './workbench-report'
import { useBannerRotation } from './useBannerRotation'
import { studentIds } from '../results-center/finding-groups'

const props = defineProps<{
  session: SessionSummary; overview: WorkbenchOverview | null; action?: TodoRow; step?: StepProgressStep; busy: boolean
  finished: boolean; pending: ReviewQuestionSummary[]; report?: ExamReport; picks: Cause[]
  blocked: boolean; issue: string; candidate?: Cause; smallGroup?: Cause
  restore?: BannerPosition
}>()
const emit = defineEmits<{ choose: []; open: [path: string]; select: [step: string]; lesson: []; retry: []; prepareResults: [] }>()
const progress = computed(() => props.overview?.progress)
const review = computed(() => props.overview?.review)
const imported = computed(() => props.session.kind === 'zhixue_import')
const canView = computed(() => examHasResults(props.session, progress.value))
const scoreArt = computed(() => props.finished || (!props.overview && (imported.value || props.session.grading_state === 'completed')))
const reviewing = computed(() => props.action?.id === 'review')
const status = computed(() => !props.overview ? '读取中' : props.report ? imported.value ? '已导入' : '已完成'
  : props.finished ? '成绩' : reviewing.value ? '待复核' : props.busy ? '进行中' : props.action?.module ?? props.step?.label)
const pages = computed(() => {
  // 讲评入口随考试类型变化，取消最后一项选择也应留在当前页。
  if (props.report) return ['成绩分布', ...(props.report.questions.length ? ['题目得分率'] : []),
    ...(!imported.value ? ['讲评重点'] : [])]
  return reviewing.value && props.pending.length ? ['复核进度', '按题复核'] : ['复核进度']
})
const { root, paused, hover, focusChanged, select, index, rotating, duration } = useBannerRotation(pages,
  computed(() => props.blocked), props.restore?.slide)
const slide = computed(() => pages.value[index.value])
const focus = ref(props.restore?.question)
const focusedIndex = computed(() => Math.max(0, props.report?.questions.findIndex(q => q.questionId === focus.value) ?? 0))
const question = computed(() => props.report?.questions[focusedIndex.value])
if (props.restore) paused.value = props.restore.paused
defineExpose({ position: (): BannerPosition => ({
  slide: slide.value, paused: paused.value, question: question.value?.questionId,
}) })
function openQuestion(q: ExamReport['questions'][number]) {
  const tab = q.combinedGroup ? 'details' : 'analysis'
  emit('open', `/results?session=${props.session.id}&tab=${tab}&question=${encodeURIComponent(q.questionId)}`)
}
const largest = computed(() => Math.max(1, ...(props.report?.bands ?? []).map(b => b.count)))
const involved = computed(() => studentIds(props.picks.flatMap(c => c.rows)).length)
const group = computed(() => props.candidate ?? props.smallGroup)
const axisStep = computed(() => Math.max(1, Math.ceil((props.report?.questions.length ?? 0) / 7)))
// 保持横轴的抽样步长，选中的短题号优先占用相邻刻度的空间。
function showRateLabel(index: number, label: string) {
  if (label.length > 3) return false
  const tick = index % axisStep.value === 0
  if (!question.value || questionLabel(question.value.questionId).length > 3) return tick
  return index === focusedIndex.value || (tick && Math.abs(index - focusedIndex.value) > Math.floor(axisStep.value / 2))
}
const secondary = computed(() => props.report ? imported.value ? '逐题分析' : '课堂讲评' : !props.finished && canView.value ? '查看成绩' : '')
const primary = computed(() => props.finished ? '查看成绩' : props.action?.action ?? (props.busy ? '查看进度' : '进入' + (props.step?.label ?? '批改')))
const pct = (value: number | null) => value === null ? '—' : (100 * value).toFixed(1) + '%'
const queue = computed(() => props.pending.slice(0, 4))
function onBlur() { void nextTick(focusChanged) }
</script>
<template>
  <section ref="root" class="workbench-banner workbench-current" :data-slide="slide"
    aria-roledescription="轮播" aria-label="所选考试" @mouseenter="hover = true" @mouseleave="hover = false"
    @focusin="focusChanged" @focusout="onBlur">
    <svg class="landscape" aria-hidden="true" viewBox="0 0 1100 250" preserveAspectRatio="none">
      <path fill="currentColor" opacity=".15" d="M118 250C277 248 344 171 475 191S685 213 837 91Q949 2 1100 33V250Z"/>
      <path fill="white" opacity=".55" d="M0 208C203 278 287 219 430 193S675 220 805 139Q989 27 1100 58V250H0Z"/>
      <path fill="currentColor" opacity=".31" d="M210 250C321 246 371 199 457 201S681 264 832 167Q977 75 1100 110V250Z"/>
      <path fill="currentColor" opacity=".44" d="M348 250C476 226 568 264 740 198S945 146 1100 192V250Z"/>
      <path fill="none" stroke="white" opacity=".75" d="M152 250C386 239 427 65 680 154S948 251 1100 126"/>
    </svg>
    <header>
      <div class="exam">
        <span class="state">{{ status }}</span>
        <button id="workbench-picker" type="button" class="picker" :title="session.name" @click="$emit('choose')">
          <span class="workbench-exam-name" elementtiming="workbench-exam">{{ session.name }}</span><ChevronDown :size="16" />
        </button>
      </div>
      <div v-if="pages.length > 1" class="player" role="group" aria-label="切换轮播内容">
        <button v-for="(page, i) in pages" :key="page" type="button" :aria-pressed="index === i" @click="select(i)">
          {{ page }}
          <i v-if="index === i" :style="{ animationDuration: duration + 'ms', animationPlayState: rotating ? 'running' : 'paused' }" />
        </button>
        <button type="button" :aria-label="paused ? '播放轮播' : '暂停轮播'" :title="paused ? '播放轮播' : '暂停轮播'" @click="paused = !paused">
          <Play v-if="paused" :size="13" /><Pause v-else :size="13" />
        </button>
      </div>
    </header>
    <div :key="slide" class="slide" aria-live="off">
      <template v-if="report && slide === '成绩分布'">
        <div class="copy">
          <h2>平均分 <em>{{ formatScore(report.summary.average) }}</em><small> / {{ formatScore(report.max) }}</small></h2>
          <p>及格率 <b>{{ pct(report.summary.passRate) }}</b>　优秀率 <b>{{ pct(report.summary.excellentRate) }}</b></p>
        </div>
        <img class="accent-art" src="../../assets/workbench-scores.svg?inline" alt="" />
        <div class="graphic histogram">
          <div class="plot">
            <button v-for="b in report.bands" :id="'workbench-band-' + b.id" :key="b.id" type="button" :data-band="b.id"
              :title="b.label + ' ' + b.range + ' · ' + b.count + ' 人，查看成绩明细'"
              @click="$emit('open', `/results?session=${session.id}&tab=details&band=${b.id}`)">
              <b>{{ b.count }}</b><i :style="{ height: b.count / largest * 66 + '%' }" /><span>{{ b.label }}</span>
            </button>
          </div>
          <span>共 {{ report.summary.completeCount }} 人 · 点分数段看名单 ›</span>
        </div>
      </template>
      <template v-else-if="report && question && slide === '题目得分率'">
        <div class="copy">
          <h2>第 {{ questionLabel(question.questionId) }} 题 <em>{{ pct(question.rate) }}</em></h2>
          <p>满分 {{ formatScore(question.max) }} 分 · {{ question.structure.full }} 人满分 · {{ question.structure.zero }} 人零分</p>
        </div>
        <img class="accent-art" src="../../assets/workbench-target.svg" alt="" />
        <div class="graphic rates">
          <div class="plot">
            <button v-for="(q, i) in report.questions" :id="'workbench-rate-' + q.questionId" :key="q.questionId" type="button"
              :class="{ low: (q.rate ?? 0) < .6, selected: question === q }"
              :aria-label="'第 ' + questionLabel(q.questionId) + ' 题，得分率 ' + pct(q.rate)"
              :title="q.combinedGroup ? '查看合并给分明细' : '查看本题分析'"
              @mouseenter="focus = q.questionId" @focus="focus = q.questionId" @click="focus = q.questionId; openQuestion(q)">
              <i :style="{ height: Math.min(100, (q.rate ?? 0) * 100) + '%' }" />
              <span v-if="showRateLabel(i, questionLabel(q.questionId))" aria-hidden="true">{{ questionLabel(q.questionId) }}</span>
            </button>
          </div>
          <span>{{ report.questions.length }} 题 · 虚线 60% · {{ question.combinedGroup ? '点柱看明细' : '点柱看分析' }} ›
            <b class="rate-value">{{ pct(question.rate) }}</b>
          </span>
        </div>
      </template>
      <template v-else-if="report && slide === '讲评重点'">
        <div class="copy lesson-copy">
          <template v-if="picks.length">
            <h2>已选 <em>{{ picks.length }}</em> 处讲评重点</h2>
            <p>涉及 {{ involved }} 人 · 跨题按人去重</p>
          </template>
          <template v-else-if="group">
            <h2 v-if="candidate">候选讲评 · <em>{{ group.students.length }}</em> 人同类失误</h2>
            <h2 v-else><em>{{ group.students.length }}</em> 人可小组跟进</h2>
            <p class="group-summary" :title="group.title">第 {{ group.questions.map(questionLabel).join('、') }} 题 · {{ group.title }}</p>
          </template>
          <template v-else>
            <h2>准备课堂讲评</h2>
            <p v-if="issue">{{ issue }}，可先查看成绩。</p>
            <p v-else-if="report.questions.length">共 {{ report.questions.length }} 道计分题，可进入课堂讲评逐题选择。</p>
            <p v-else>查看本场成绩，选择要讲的题目。</p>
          </template>
        </div>
        <img class="art" src="../../assets/workbench-lesson.svg" alt="" />
      </template>
      <template v-else-if="slide === '按题复核'">
        <div class="copy">
          <h2><em>{{ review?.question_count }}</em> 道题待复核</h2>
          <p>{{ pending.length > 4 ? '显示待复核项最多的 4 道题' : '按待复核项数排列' }}，点击题号开始复核。</p>
        </div>
        <img class="accent-art" src="../../assets/workbench-review.svg" alt="" />
        <div class="graphic queue">
          <button v-for="q in queue" :id="'workbench-pending-' + q.question_id" :key="q.question_id" type="button"
            @click="$emit('open', '/grading?scope=ai_review&question=' + encodeURIComponent(q.question_id))">
            第 {{ questionLabel(q.question_id) }} 题<i><i :style="{ width: q.needs_review_count / queue[0]!.needs_review_count * 100 + '%' }" /></i>
            <b>{{ q.needs_review_count }} 项</b>
          </button>
        </div>
      </template>
      <template v-else>
        <div class="copy">
          <template v-if="!overview">
            <h2>正在读取本场进度</h2>
          </template>
          <template v-else-if="finished">
            <h2>{{ issue || '正在读取成绩' }}</h2>
            <AppButton v-if="issue" size="small" @click="$emit('retry')">重新读取</AppButton>
          </template>
          <template v-else-if="reviewing && review">
            <h2><em>{{ review.item_count }}</em> 项评分待复核</h2>
            <p>{{ progress?.graded_papers }} 份答卷已批改，涉及 {{ review.question_count }} 道待复核题。</p>
          </template>
          <template v-else>
            <h2>{{ action?.title ?? (busy ? '正在处理答卷' : step?.label) }}</h2>
            <p>{{ action?.fact ?? step?.hint }}</p>
          </template>
        </div>
        <img v-if="scoreArt" class="accent-art" src="../../assets/workbench-scores.svg?inline" alt="" />
        <img v-else class="art" src="../../assets/workbench-review.svg" alt="" />
      </template>
    </div>
    <footer v-if="overview">
      <AppButton :id="finished ? 'workbench-results' : 'workbench-open-' + (action?.id ?? 'step')" variant="primary"
        @pointerenter="finished && $emit('prepareResults')" @focus="finished && $emit('prepareResults')"
        @click="finished ? $emit('open', '/results') : action ? $emit('open', action.path) : $emit('select', step?.id ?? 'grade')">
        {{ primary }}<ArrowRight :size="17" />
      </AppButton>
      <AppButton v-if="secondary" id="workbench-secondary-action" variant="ghost" @pointerenter="!report && $emit('prepareResults')" @focus="!report && $emit('prepareResults')"
        @click="report && !imported ? $emit('lesson') : $emit('open', report ? '/results?tab=analysis' : '/results')">
        {{ secondary }}<ChevronRight :size="16" />
      </AppButton>
    </footer>
  </section>
</template>
<style scoped src="./workbench-banner.css"></style>
