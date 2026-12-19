<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Check, ChevronRight, Plus } from '@lucide/vue'
import type { Finding } from '../../api/overview-findings'
import { useResultsCenterStore } from '../../stores/results-center'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import FindingComparison from '../results-center/FindingComparison.vue'
import { classDisplayLabel } from '../results-center/results-overview'
import { groupBy, usable } from '../results-center/finding-groups'
import { candidateMinimum, causeKey, questionLabel, repeatMinimum, singleMinimum, type Cause, type EvidencePosition, type Highlights } from './workbench-report'

const props = defineProps<{ data: Highlights; session: number; lessonTarget?: HTMLElement }>()
const scores = useResultsCenterStore()
const emit = defineEmits<{ open: [path: string] }>()
const chosen = defineModel<Cause[]>('chosen', { required: true })
const position = defineModel<EvidencePosition>('position', { required: true })
const active = computed(() => {
  const options = [...props.data.suggested, props.data.small].filter((c): c is Cause => !!c)
  return options.find(c => causeKey(c) === position.value.cause) ?? options[0]
})
const fact = computed(() => active.value?.examples.find(f => f.question_id === position.value.question)
  ?? active.value?.examples.find(usable) ?? active.value?.examples[0])
const included = computed(() => active.value && chosen.value.includes(active.value))
const spread = computed(() => props.data.spread)
const people = computed(() => groupBy(active.value?.rows ?? [], f => f.student_id))
const rows = computed(() => position.value.student && active.value && causeKey(active.value) === position.value.cause
  ? people.value.get(position.value.student) : undefined)
const roster = ref<HTMLElement>()
const records = ref<HTMLElement>()
watch([roster, records, () => position.value.student], async () => {
  await nextTick()
  const list = roster.value
  if (records.value) records.value.scrollTop = position.value.recordsTop ?? 0
  if (list && position.value.listTop) list.scrollTop = position.value.listTop
  const selected = list?.querySelector<HTMLElement>('[aria-pressed=true]')
  if (list && selected) {
    const { top, bottom } = selected.getBoundingClientRect()
    const bounds = list.getBoundingClientRect()
    list.scrollTop += Math.min(0, top - bounds.top) + Math.max(0, bottom - bounds.bottom)
  }
}, { immediate: true, flush: 'post' })
function select(c: Cause) {
  if (c !== active.value) position.value = { cause: causeKey(c) }
}
function toggle() {
  const c = active.value
  if (c) chosen.value = included.value ? chosen.value.filter(x => x !== c) : [...chosen.value, c]
}
function showPeople(student?: number) {
  if (!active.value || student === position.value.student) return
  position.value = { cause: causeKey(active.value), question: fact.value?.question_id, student,
    expanded: position.value.expanded, listTop: roster.value?.scrollTop }
}
function expandRecord(index: number, expanded: boolean) {
  const open = new Set(position.value.openRecords)
  if (expanded) open.add(index)
  else open.delete(index)
  position.value = { ...position.value, openRecords: [...open] }
}
function identity(id: number) {
  const s = props.data.scope.studentsById.get(id)!
  return [classDisplayLabel(s.class_name ?? ''), s.student_name, s.student_code].filter(Boolean).join(' · ')
}
function openQuestion(question: string) {
  emit('open', '/results?tab=analysis&session=' + props.session + '&question=' + encodeURIComponent(question))
}
function review(f: Finding) {
  const item = props.data.scope.studentsById.get(f.student_id)?.items.find(i => i.question_id === f.question_id)
  if (!item) return
  scores.setReviewNavigation({ sessionId: props.session, studentIds: [...people.value.keys()] })
  const params = new URLSearchParams({ session: String(props.session), question: f.question_id,
    item: item.review_item_id, student: String(f.student_id), scope: 'all', entry: 'results' })
  emit('open', '/grading?' + params)
}
</script>
<template>
  <aside class="workbench-panel workbench-side causes">
    <header class="workbench-panel-heading">
      <h2>本场错因</h2>
      <AppHelpTooltip label="筛选依据">
        <p><b>重点讲</b>　至少 {{ repeatMinimum }} 人在两道或更多题的同一关键步骤犯同类错误，反复人数超过按各班各题失分名单估算的随机重叠人数加两倍标准差。</p>
        <p><b>简短提醒</b>　同题、同一步骤和同一归类至少 {{ singleMinimum }} 人出现相同错因。优先展示有更多作答可对照的错因。</p>
        <p><b>候选讲评</b>　没有上述推荐时，选一组 {{ candidateMinimum }}～{{ singleMinimum - 1 }} 人的共同错因，至少一半人有作答可对照。需手动加入讲评。</p>
        <p>最多预选两处，每组按学生去重。其他共同错法可单列跟进。空白、未做完、原因不明或记录不全的作答不推断错因。</p>
      </AppHelpTooltip>
    </header>
    <button v-for="(c, i) in data.suggested" :key="i" type="button" class="choice app-choice-mark" :aria-pressed="active === c" @click="select(c)">
      <span class="line">
        <span v-if="c === data.candidate" class="tag candidate">候选讲评</span>
        <span v-else class="tag" :class="{ brief: !c.repeat.length }">{{ c.repeat.length ? '重点讲' : '简短提醒' }}</span>
        <span>第 {{ c.questions.map(questionLabel).join('、') }} 题</span>
      </span>
      <strong>{{ c.title }}</strong>
      <span class="line counts">
        <span>{{ c.students.length }} 人同类失误</span>
        <span v-if="c.repeat.length">{{ c.repeat.length }} 人跨题反复 · 随机重叠预计 {{ c.expectedRepeat.toFixed(1) }} 人</span>
        <span>{{ c.evidenceCount ? c.evidenceCount + ' 人有作答可对照' : '暂无可对照的作答' }}</span>
        <b v-if="chosen.includes(c)"><Check :size="14" />已选</b>
      </span>
    </button>
    <p v-if="!data.suggested.length" class="hint">暂无达到全班讲评条件的共同错因。</p>
    <div v-if="spread" class="spread">
      <div class="line">
        <strong>第 {{ questionLabel(spread.id) }} 题 · 失分分布</strong>
        <AppButton id="workbench-spread" size="small" variant="ghost" @click="openQuestion(spread.id)">查看本题分析<ChevronRight :size="14" /></AppButton>
      </div>
      <div class="meter"><i :style="{ width: spread.known / spread.total * 100 + '%' }" /></div>
      <div class="line counts"><span>{{ spread.total }} 人失分</span><span>明确错因 {{ spread.known }} 人</span>
        <span>难以判断 {{ spread.unknown }} 人</span></div>
    </div>
    <button v-if="data.small" class="small-group app-choice-mark" :aria-pressed="active === data.small" type="button" @click="select(data.small)">
      <span class="tag">{{ chosen.includes(data.small) ? '已选' : '小组跟进' }}</span>
      <span>{{ data.small.students.length }} 人 · {{ data.small.title }}</span>
    </button>
    <div class="all">
      <AppButton id="workbench-causes" variant="ghost" size="small" @click="emit('open', '/results?tab=causes&session=' + session)">全部错因分析<ChevronRight :size="15" /></AppButton>
    </div>
  </aside>
  <Teleport v-if="active && fact && lessonTarget" :to="lessonTarget">
    <section class="workbench-panel lesson-detail">
      <header class="workbench-panel-heading">
        <h2>{{ active.title }}</h2>
        <span v-if="!rows && active.questions.length === 1" class="single-question">第 {{ questionLabel(fact.question_id) }} 题</span>
        <div v-else-if="!rows" class="questions">
          <AppButton v-for="q in active.questions" :key="q" size="small"
            :variant="fact.question_id === q ? 'secondary' : 'ghost'" :aria-pressed="fact.question_id === q"
            @click="position = { cause: causeKey(active), question: q }">第 {{ questionLabel(q) }} 题</AppButton>
        </div>
      </header>
      <div v-if="rows" id="workbench-evidence" class="evidence">
        <div ref="roster" class="people" role="group" aria-label="选择学生" @scroll="position.listTop = roster?.scrollTop">
          <button v-for="[id] in people" :key="id" type="button" class="app-choice-mark" :title="identity(id)" :aria-label="identity(id)"
            :aria-pressed="position.student === id" @click="showPeople(id)">
            <small>{{ classDisplayLabel(data.scope.studentsById.get(id)?.class_name ?? '') }}</small>
            <b>{{ data.scope.studentsById.get(id)?.student_name }}</b>
          </button>
        </div>
        <div :key="position.student" ref="records" class="records" aria-label="失分证据" role="region"
          @scroll="position.recordsTop = records?.scrollTop">
          <article v-for="(f, i) in rows" :key="i">
            <div class="line">
              <strong>第 {{ questionLabel(f.question_id) }} 题</strong>{{ f.score }} / {{ f.max_score }} 分
              <div class="record-actions">
                <AppButton v-if="rows.length > 1" :id="'workbench-question-' + i" variant="ghost" size="small"
                  @click="openQuestion(f.question_id)">查看本题分析<ChevronRight :size="14" /></AppButton>
                <AppButton :id="'workbench-paper-' + i" variant="ghost" size="small" @click="review(f)">查看作答<ChevronRight :size="14" /></AppButton>
              </div>
            </div>
            <FindingComparison :fact="f" :expanded="position.openRecords?.includes(i) ?? false"
              @update:expanded="expandRecord(i, $event)" />
          </article>
        </div>
      </div>
      <FindingComparison v-else v-model:expanded="position.expanded" :fact="fact" />
      <footer>
        <AppButton id="workbench-show-evidence" variant="disclosure" size="small" :aria-expanded="!!rows"
          @click="showPeople(rows ? undefined : active.repeat[0] ?? fact.student_id)">
          {{ rows ? '收起证据' : '查看 ' + active.students.length + ' 人的证据' }}
        </AppButton>
        <AppButton v-if="!rows || rows.length === 1" id="workbench-question" variant="ghost" size="small"
          @click="openQuestion(rows?.[0]?.question_id ?? fact.question_id)">查看本题分析<ChevronRight :size="14" /></AppButton>
        <AppButton size="small" :variant="included ? 'secondary' : 'primary'" :aria-pressed="included"
          :title="included ? '从本次讲评重点移出' : '加入本次讲评重点'" @click="toggle">
          <Check v-if="included" :size="15" /><Plus v-else :size="15" />{{ included ? '已加入讲评' : '加入讲评' }}
        </AppButton>
      </footer>
    </section>
  </Teleport>
</template>
<style scoped src="./workbench-causes.css"></style>
