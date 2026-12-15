<script setup lang="ts">
import { computed, defineAsyncComponent, ref, shallowRef, watch } from 'vue'
import { Check, ChevronRight, CircleHelp, Plus, Presentation } from '@lucide/vue'
import type { Finding } from '../../api/overview-findings'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { classDisplayLabel } from '../results-center/results-overview'
import { groupBy, stateNames, studentIds, usable } from '../results-center/finding-groups'
import { candidateMinimum, questionLabel, repeatMinimum, singleMinimum, type Cause, type Highlights } from './workbench-report'

const FindingComparison = defineAsyncComponent(() => import('../results-center/FindingComparison.vue'))
const props = defineProps<{ data: Highlights; session: number; lessonTarget?: HTMLElement }>()
const emit = defineEmits<{ open: [path: string] }>()
const chosen = defineModel<Cause[]>('chosen', { required: true })
const dialog = defineModel<'people' | 'spread' | 'lesson' | 'rules' | null>('dialog', { required: true })
const active = shallowRef<Cause>()
const example = ref(0)
const fact = computed(() => active.value?.examples[example.value])
const included = computed(() => active.value && chosen.value.includes(active.value))
const spread = computed(() => props.data.spread)
const known = computed(() => {
  const records = props.data.scope.byItem.get(spread.value?.id ?? '') ?? []
  return [...groupBy(records, f => f.title || [f.skill?.label, f.kind].filter(Boolean).join(' · '))]
    .map(([label, facts]) => ({ label, count: studentIds(facts).length })).sort((a, b) => b.count - a.count)
})
const labels = { people: '失分证据', spread: '失分分布', lesson: '本次讲评重点', rules: '筛选依据' }
function select(c?: Cause) {
  active.value = c
  example.value = Math.max(0, c?.examples.findIndex(usable) ?? 0)
}
watch(() => props.data, data => { select(data.suggested[0] ?? data.small) }, { immediate: true })
function toggle() {
  const c = active.value
  if (c) chosen.value = included.value ? chosen.value.filter(x => x !== c) : [...chosen.value, c]
}
const person = ref<number>()
const people = computed(() => groupBy(active.value?.rows ?? [], f => f.student_id))
const rows = computed(() => person.value ? people.value.get(person.value) : [])
function showPeople() {
  person.value = active.value?.repeat[0] ?? fact.value?.student_id
  dialog.value = 'people'
}
function identity(id: number) {
  const s = props.data.scope.studentsById.get(id)!
  return [classDisplayLabel(s.class_name ?? ''), s.student_name, s.student_code].filter(Boolean).join(' · ')
}
function openQuestion(question: string, tab = 'analysis') {
  emit('open', '/results?tab=' + tab + '&session=' + props.session + '&question=' + encodeURIComponent(question))
}
function review(f: Finding) {
  const item = props.data.scope.studentsById.get(f.student_id)?.items.find(i => i.question_id === f.question_id)
  if (!item) return
  const params = new URLSearchParams({ session: String(props.session), question: f.question_id,
    item: item.review_item_id, student: String(f.student_id), scope: 'all', entry: 'results' })
  emit('open', '/grading?' + params)
}
</script>
<template>
  <aside class="workbench-panel workbench-side causes">
    <header class="workbench-panel-heading">
      <h2>本场错因</h2>
      <AppButton variant="ghost" size="small" @click="dialog = 'rules'">
        <CircleHelp :size="15" />筛选依据
      </AppButton>
    </header>
    <button v-for="(c, i) in data.suggested" :key="i" type="button" class="choice" :aria-pressed="active === c" @click="select(c)">
      <span class="line">
        <span v-if="c === data.candidate" class="tag candidate">候选讲评</span>
        <span v-else class="tag" :class="{ brief: !c.repeat.length }">{{ c.repeat.length ? '重点讲' : '简短提醒' }}</span>
        <span>第 {{ c.questions.map(questionLabel).join('、') }} 题</span><ChevronRight :size="16" />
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
        <AppButton size="small" variant="ghost" @click="dialog = 'spread'">看分布<ChevronRight :size="14" /></AppButton>
      </div>
      <div class="meter"><i :style="{ width: spread.known / spread.total * 100 + '%' }" /></div>
      <div class="line counts"><span>{{ spread.total }} 人失分</span><span>明确错因 {{ spread.known }} 人</span>
        <span>难以判断 {{ spread.unknown }} 人</span></div>
    </div>
    <button v-if="data.small" class="small-group" :aria-pressed="active === data.small" type="button" @click="select(data.small)">
      <span class="tag">{{ chosen.includes(data.small) ? '已选' : '小组跟进' }}</span>
      <span>{{ data.small.students.length }} 人 · {{ data.small.title }}</span><ChevronRight :size="15" />
    </button>
    <div class="all">
      <AppButton variant="ghost" size="small" @click="emit('open', '/results?tab=causes')">全部错因分析<ChevronRight :size="15" /></AppButton>
    </div>
  </aside>
  <Teleport v-if="active && fact && lessonTarget" :to="lessonTarget">
    <section class="workbench-panel lesson-detail">
      <header class="workbench-panel-heading">
        <h2>{{ active.title }}</h2>
        <div class="questions">
          <AppButton v-for="(q, i) in active.questions" :key="q" size="small"
            :variant="example === i ? 'secondary' : 'ghost'" :aria-pressed="example === i"
            @click="example = i">第 {{ questionLabel(q) }} 题</AppButton>
        </div>
      </header>
      <FindingComparison :fact="fact" />
      <footer>
        <AppButton variant="ghost" size="small" @click="showPeople">查看 {{ active.students.length }} 人的证据<ChevronRight :size="15" /></AppButton>
        <AppButton variant="ghost" size="small" @click="openQuestion(fact.question_id)">查看本题</AppButton>
        <AppButton size="small" :variant="included ? 'secondary' : 'primary'" :aria-pressed="included"
          :title="included ? '从本次讲评重点移出' : '加入本次讲评重点'" @click="toggle">
          <Check v-if="included" :size="15" /><Plus v-else :size="15" />{{ included ? '已加入讲评' : '加入讲评' }}
        </AppButton>
      </footer>
    </section>
  </Teleport>
  <AppDialog :open="!!dialog" :title="dialog ? labels[dialog] : ''" @update:open="!$event && (dialog = null)">
    <div v-if="dialog === 'rules'" class="rules">
      <p><b>重点讲</b>　至少 {{ repeatMinimum }} 人在两道或更多题的同一关键步骤犯同类错误，且反复人数明显高于随机重叠的预期。</p>
      <p>按各班每道题的失分名单和这类错因的人数，估算随机分配错因时会有几人反复出错。实际人数超过预期加两倍估算标准差，才列为重点。</p>
      <p><b>简短提醒</b>　同一道题至少 {{ singleMinimum }} 人有相同错因，按评分步骤和已有归类分开统计。优先展示有更多学生作答可与本步参考写法对照的错因。</p>
      <p><b>候选讲评</b>　没有以上推荐时，从 {{ candidateMinimum }}～{{ singleMinimum - 1 }} 人的共同错因中选一组，至少一半人有作答可对照。点击「加入讲评」才会选中。</p>
      <p>最多预选两处，其他共同错法可单列为小组跟进。每组按学生去重。空白、未做完、原因不明或缺少有效记录的作答不推断错因。</p>
    </div>
    <template v-if="dialog === 'people' && active">
      <p>{{ active.title }} · {{ active.students.length }} 人</p>
      <div class="people">
        <button v-for="[id, items] in people" :key="id" type="button" :aria-pressed="person === id" @click="person = id">
          {{ identity(id) }} · 第 {{ [...new Set(items.map(r => questionLabel(r.question_id)))].join('、') }} 题
        </button>
      </div>
      <div v-for="(f, i) in rows" :key="i">
        <div class="line"><b>第 {{ questionLabel(f.question_id) }} 题 · {{ f.score }} / {{ f.max_score }} 分</b>
          <AppButton variant="ghost" size="small" @click="review(f)">查看作答</AppButton></div>
        <FindingComparison :fact="f" />
      </div>
    </template>
    <template v-if="dialog === 'spread' && spread">
      <p>第 {{ questionLabel(spread.id) }} 题共 {{ spread.total }} 人失分，其中 {{ spread.known }} 人有明确错因。</p>
      <div v-if="known.length" class="state-row">
        <p v-for="item in known" :key="item.label">{{ item.label }} · {{ item.count }} 人</p>
        <small v-if="known.length > 1">同一学生可能涉及多种错因，各项人数不能相加。</small>
      </div>
      <div v-for="[key, members] in spread.states" :key="key" class="state-row">
        <b>{{ stateNames[key] }} · {{ members.length }} 人</b>
        <p>{{ members.map(s => s.student_name).join('、') }}</p>
      </div>
      <AppButton @click="openQuestion(spread.id)">查看本题分析</AppButton>
    </template>
    <template v-if="dialog === 'lesson'">
      <p>已选 {{ chosen.length }} 处，涉及 {{ studentIds(chosen.flatMap(c => c.rows)).length }} 人。选择题号定位到课堂讲评，本次选择仅在当前首页有效。</p>
      <div v-for="(c, i) in chosen" :key="i" class="state-row">
        <b>{{ i + 1 }}. {{ c.title }}</b>
        <div class="questions">
          <AppButton v-for="q in c.questions" :key="q" size="small" @click="openQuestion(q, 'lesson')">第 {{ questionLabel(q) }} 题<ChevronRight :size="14" /></AppButton>
        </div>
      </div>
      <AppButton variant="primary" @click="openQuestion(chosen[0]!.questions[0]!, 'lesson')"><Presentation :size="16" />从第一处开始讲评</AppButton>
    </template>
  </AppDialog>
</template>
<style scoped src="./workbench-causes.css"></style>
