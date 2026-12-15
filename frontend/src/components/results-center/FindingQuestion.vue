<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { useElementVisibility, useEventListener } from '@vueuse/core'
import { ChevronDown, ChevronLeft, ChevronRight, FileSearch } from '@lucide/vue'
import { fetchReviewItems, fetchReviewRubric } from '../../api/review'
import type { ResultsCenterStudent } from '../../api/results-center'
import type { Finding } from '../../api/overview-findings'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import FindingComparison from './FindingComparison.vue'
import FindingsRoster from './FindingsRoster.vue'
import { firstLossSteps, wrongChoiceRosters, type FindingsQuestion } from './overview-findings'
import { lectureGroups, stateNames, studentIds, type FindingScope, type Selection } from './finding-groups'
import { compareByRate, formatRate, resolvedItemScore } from './results-overview'
import type { AnswerRoster } from './CauseDetailDrawer.vue'

const props = defineProps<{
  sessionId: number; sessionName: string; data: FindingScope; questions: FindingsQuestion[]
  students: ResultsCenterStudent[]; selected?: Selection; ready: boolean; blocked: boolean
}>()
const emit = defineEmits<{
  locate: [qid: string]; diagnose: [qid: string]; answers: [event: MouseEvent, roster: AnswerRoster]
}>()
const host = ref<HTMLElement>()
const visible = useElementVisibility(host)
const sorted = computed(() => [...props.questions].sort(compareByRate))
const suggested = computed(() => sorted.value.filter(r => r.rate !== null && r.rate < .6 && r.structure.resolved))
const all = ref(false)
const options = computed(() => all.value || !suggested.value.length ? sorted.value : suggested.value)
const selectedId = ref('')
const row = computed(() => options.value.find(r => r.questionId === selectedId.value) ?? options.value[0])
const qid = computed(() => row.value?.questionId ?? '')
const index = computed(() => options.value.findIndex(r => r === row.value))
const miss = computed(() => row.value ? row.value.structure.zero + row.value.structure.partial : 0)
const choice = computed(() => ['choice','single_choice'].includes(row.value?.questionType ?? ''))
const objective = computed(() => choice.value || ['fill_blank','judgement','true_false'].includes(row.value?.questionType ?? ''))
const choices = computed(() => row.value ? wrongChoiceRosters(row.value, props.students) : [])
const remainder = computed(() => miss.value - choices.value.reduce((sum, e) => sum + e.members.length, 0))
const facts = computed(() => props.data.byItem.get(qid.value) ?? [])
const groups = computed(() => lectureGroups(facts.value))
const statuses = computed(() => props.data.statuses.get(qid.value))
const expanded = ref(0)
const picked = ref(0)
const exact = shallowRef<Finding>()
const group = computed(() => groups.value[expanded.value])
const sample = computed(() => exact.value && group.value?.rows.includes(exact.value) ? exact.value : group.value?.examples[picked.value])
const matching = computed(() => studentIds(group.value?.rows.filter(f => f.kind === sample.value?.kind && f.step === sample.value.step) ?? []).length)
function rate(r: FindingsQuestion) {
  return r.rate !== null && r.rate < .6 && formatRate(r.rate) === '60%' ? Math.floor(r.rate * 1000) / 10 + '%' : formatRate(r.rate)
}
function openGroup(i: number) {
  expanded.value = i
  picked.value = 0
  exact.value = undefined
}
function choose(id: string) {
  selectedId.value = id
  openGroup(0)
  void nextTick(() => {
    const button = host.value?.querySelector<HTMLElement>('[aria-current=true]')
    const list = button?.parentElement
    if (button && list) {
      const rect = button.getBoundingClientRect(), bounds = list.getBoundingClientRect()
      if (list.scrollWidth > list.clientWidth) list.scrollLeft += rect.left - bounds.left - (bounds.width - rect.width) / 2
      if (rect.top < bounds.top) list.scrollTop -= bounds.top - rect.top
      if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom
    }
  })
}
watch(() => props.selected, selection => {
  if (!selection) return
  all.value = !suggested.value.some(r => r.questionId === selection.questionId)
  choose(selection.questionId)
  const f = selection.fact
  if (!f) return
  const i = groups.value.findIndex(g => g.rows.includes(f))
  if (i >= 0) {
    expanded.value = i
    picked.value = group.value!.examples.findIndex(e => e.student_id === f.student_id)
    exact.value = f
    void nextTick(() => host.value?.querySelector('.sample')?.scrollIntoView({ block: 'nearest' }))
  }
}, { immediate: true })
function changeQuestion(delta: number) {
  const next = options.value[index.value + delta]
  if (next) choose(next.questionId)
}
function changeSample(delta: number) {
  const n = group.value?.examples.length ?? 0
  if (!n) return
  picked.value = (picked.value + delta + n) % n
  exact.value = undefined
}
useEventListener('keydown', (e: KeyboardEvent) => {
  if (props.blocked || !visible.value || e.defaultPrevented || e.isComposing || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey) return
  if (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable],[role=dialog],[role=combobox],[role=listbox],.t-popup')) return
  const key = e.key.toLowerCase()
  if (key === 'a' || key === 'd') changeQuestion(key === 'a' ? -1 : 1)
  else if ((key === 'arrowleft' || key === 'arrowright') && group.value
      && (host.value?.contains(document.activeElement) || host.value?.matches(':hover'))) changeSample(key === 'arrowleft' ? -1 : 1)
  else return
  e.preventDefault()
})
function members(rows: Finding[]) { return studentIds(rows).map(id => props.data.studentsById.get(id)!) }
function roster(event: MouseEvent, reason: string, students: ResultsCenterStudent[], initialId: number, first = false) {
  const available = (first ? sorted.value : options.value).filter(r => !r.combinedGroup).map(r => r.questionId)
  emit('answers', event, { title: qid.value + ' 作答', questionId: qid.value, reason, initialId,
    students: students.map(student => {
      const lost = new Set(student.items.filter(i => (resolvedItemScore(i) ?? i.max_score) < i.max_score).map(i => i.question_id))
      const questionIds = available.filter(id => first || id === qid.value || lost.has(id))
      return { ...student, papers: [{ sessionId: props.sessionId, sessionName: props.sessionName, questionIds }] }
    }),
  })
}
const stepRows = shallowRef<ReturnType<typeof firstLossSteps>>([])
const located = computed(() => stepRows.value.reduce((n, s) => n + s.members.length, 0))
const stepRetry = ref(0)
const stepError = ref(false)
const loading = ref(false)
const eligible = computed(() => !objective.value && !row.value?.combinedGroup && Boolean(row.value?.structure.partial))
watch([qid, eligible, stepRetry], async ([id, enabled], _, onCleanup) => {
  stepRows.value = []
  stepError.value = false
  loading.value = Boolean(id && enabled)
  if (!id || !enabled) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const signal = controller.signal
  try {
    const rubric = await fetchReviewRubric(props.sessionId, id, signal)
    if (signal.aborted || !rubric?.points.length || !rubric.points.every(p => p.process_required)) return
    const items = await fetchReviewItems(props.sessionId, id, { scope: 'all', signal })
    if (!signal.aborted) stepRows.value = firstLossSteps(rubric, items, props.students)
  } catch {
    if (!signal.aborted) stepError.value = true
  } finally {
    if (!signal.aborted) loading.value = false
  }
}, { immediate: true })
</script>

<template>
  <div v-if="row" ref="host" class="lecture">
    <aside>
      <div class="finding-switch" role="group" aria-label="题目范围">
        <button :aria-pressed="!all && !!suggested.length" :disabled="!suggested.length" @click="all = false; choose(suggested[0]!.questionId)">建议讲评 {{ suggested.length }}</button>
        <button :aria-pressed="all || !suggested.length" @click="all = true; choose(qid)">全部试题 {{ questions.length }}</button>
      </div>
      <small>{{ !suggested.length ? '没有得分率低于 60% 的题' : all ? '按得分率从低到高' : '得分率低于 60%' }}</small>
      <div class="topics">
        <button v-for="r in options" :key="r.questionId" :aria-current="r === row" @click="choose(r.questionId)">
          <span>{{ r.questionId }}<small>{{ r.combinedGroup ? '合并给分' : r.primaryType }}</small></span><b>{{ rate(r) }}</b>
        </button>
      </div>
      <div class="line"><small>A / D 切换题目</small>
        <AppIconButton label="上一题" size="small" :disabled="index <= 0" @click="changeQuestion(-1)"><ChevronLeft :size="16" /></AppIconButton>
        <AppIconButton label="下一题" size="small" :disabled="index >= options.length - 1" @click="changeQuestion(1)"><ChevronRight :size="16" /></AppIconButton>
      </div>
    </aside>
    <section :key="qid" class="main">
      <header class="line">
        <h3>{{ qid }}　{{ row.combinedGroup ? '合并给分' : row.primaryType }}</h3>
        <AppButton variant="ghost" size="small" @click="emit('locate', qid)">表中看这题</AppButton>
        <AppButton size="small" @click="emit('diagnose', qid)">查看诊断</AppButton>
      </header>
      <div class="stats"><span><b>{{ rate(row) }}</b> 得分率</span>已给分 {{ row.structure.resolved }} 人　未满分 {{ miss }} 人</div>
      <div v-if="choice && choices.length" class="group">
        <FindingsRoster v-for="e in choices" :key="e.key" :members="e.members" :label="e.reason"
          @open="(id, ev) => roster(ev, e.reason, e.members, id)">{{ e.reason }}</FindingsRoster>
        <small v-if="remainder > 0">另有 {{ remainder }} 人未归入以上选项</small>
      </div>
      <template v-else-if="groups.length">
        <div class="line"><h4>主要错法</h4><small>涉及 {{ studentIds(facts).length }} 人</small><small>占未满分 {{ miss }} 人的比例<span v-if="groups.reduce((n,g) => n + g.examples.length, 0) > studentIds(facts).length">，同一学生可计入多项</span></small></div>
        <article v-for="(g, i) in groups" :key="i">
          <div class="error-row">
            <button :aria-expanded="i === expanded" @click="openGroup(i === expanded ? -1 : i)">
              <ChevronDown v-if="i === expanded" :size="16" /><ChevronRight v-else :size="16" />
              <span><QuestionHtmlBlock inline typeset-text wrap :text="g.title" /><small v-if="g.goal">{{ g.goal }}</small></span>
            </button>
            <i><em :style="{ width: g.examples.length * 100 / miss + '%' }" /></i>
            <b>{{ formatRate(g.examples.length / miss) }}</b>
            <AppButton variant="ghost" size="small" aria-haspopup="dialog" :aria-label="g.title + '，' + g.examples.length + ' 人名单'"
              @click="roster($event, g.title, members(g.rows), g.examples[0]!.student_id)">{{ g.examples.length }} 人 <ChevronRight :size="14" /></AppButton>
          </div>
          <div v-if="expanded === i && sample" class="sample">
            <div class="line">
              <span><template v-if="sample.step !== null">第 {{ sample.step + 1 }} 步　</template>{{ sample.kind }}</span>
              <small v-if="matching < g.examples.length">同一步同类失误 {{ matching }} 人</small>
              <div v-if="g.examples.length > 1" class="pager">
                <AppIconButton label="上一份作答" size="small" @click="changeSample(-1)"><ChevronLeft :size="15" /></AppIconButton>
                {{ picked + 1 }} / {{ g.examples.length }} 份
                <AppIconButton label="下一份作答" size="small" @click="changeSample(1)"><ChevronRight :size="15" /></AppIconButton>
              </div>
            </div>
            <FindingComparison :fact="sample">
              <AppButton size="small" variant="ghost" @click="roster($event, g.title, members(g.rows), sample.student_id)">
                <FileSearch :size="15" />查看{{ data.studentsById.get(sample.student_id)?.student_name }}的作答
              </AppButton>
            </FindingComparison>
          </div>
        </article>
      </template>
      <p v-else>{{ row.structure.zero }} 人得 0 分，{{ row.structure.partial }} 人部分得分。{{ !miss || row.combinedGroup ? '' : choice ? '暂无可统计的错选记录。' : ready ? '没有足够的证据判断具体错法。' : '' }}</p>
      <div v-if="ready && !objective && statuses?.size" class="group">
        <div class="line"><h4>作答状态</h4><small>以下 {{ miss - studentIds(facts).length }} 人没有足够证据判断具体错法</small></div>
        <div class="line">
          <button v-for="[key, people] in statuses" :key="key" class="state" @click="roster($event, stateNames[key], people, people[0]!.student_id)">
            {{ stateNames[key] }} <b>{{ people.length }} 人</b><ChevronRight :size="14" />
          </button>
        </div>
      </div>
      <div v-if="eligible" class="group">
        <div class="line"><h4>首次失分步骤</h4><small v-if="stepRows.length">{{ row.structure.partial }} 人部分得分，{{ located }} 人可定位</small></div>
        <small v-if="loading">正在读取逐步评分…</small>
        <small v-else-if="stepError">逐步评分读取失败。<AppButton size="small" @click="stepRetry++">重新读取</AppButton></small>
        <small v-else-if="!stepRows.length">没有可核对的过程评分步骤。</small>
        <div v-else class="steps">
          <button v-for="(s,i) in stepRows" :key="i" :disabled="!s.members.length" :title="s.point.core_goal" @click="roster($event, s.point.core_goal, s.members, s.members[0]!.student_id, true)">
            第 {{ i + 1 }} 步<span>{{ s.point.core_goal }}</span><b>{{ s.members.length }} 人</b>
          </button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped src="./finding-question.css"></style>
