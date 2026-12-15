<script setup lang="ts">
import { computed, nextTick, ref, shallowRef, watch } from 'vue'
import { ArrowLeft, ArrowRight, ChevronDown, ChevronLeft, ChevronRight, FileSearch, Repeat2 } from '@lucide/vue'
import type { Finding } from '../../api/overview-findings'
import { vSelectInput } from '../../lib/utils'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '../ui/sheet'
import FindingComparison from './FindingComparison.vue'
import { bestPair, cohortRows, evidenceByStudent, facets, groupBy, studentIds,
  type Cohort, type FindingScope, type Focus, type Group } from './finding-groups'
import type { FindingsQuestion } from './overview-findings'
import { classDisplayLabel } from './results-overview'

const props = defineProps<{
  initial: Focus; open: boolean; data: FindingScope; questions: FindingsQuestion[]
}>()
const emit = defineEmits<{
  close: []; jump: [fact: Finding]; answers: [event: MouseEvent, group: Group, rows: Finding[], fact: Finding]
}>()
interface View extends Focus {
  person: number
  roster: boolean
  expanded: boolean
  pair: boolean
  question: string
}
const original = (): View => ({ ...props.initial, person: 0, roster: false, expanded: false, pair: false, question: '' })
const state = ref<View>(original())
const parent = shallowRef<View>()
watch(() => props.initial, () => {
  state.value = original()
  parent.value = undefined
})
const body = ref<HTMLElement>()
let scrollTop = 0
watch(() => props.open, open => {
  if (!open) scrollTop = body.value?.scrollTop ?? 0
  else void nextTick(() => { if (body.value) body.value.scrollTop = scrollTop })
})
const currentGroup = computed(() => {
  const group = state.value.group
  if (group.axis !== 'pair') return group
  const repeated = new Set(group.repeat)
  return { ...group, same: group.rows.filter(f => repeated.has(f.student_id)) }
})
const comparing = computed(() => ['same', 'repeat'].includes(state.value.cohort))
const prior = computed(() => {
  const g = currentGroup.value
  const kind = g.axis === 'pair' ? g.rows[0]?.kind : g.axis === 'kind' ? g.title : null
  return kind ? (props.data.history.get(kind) ?? []).filter(row => g.students.includes(row.student_id)) : []
})
const options = computed(() => {
  const g = currentGroup.value
  const list: { key: Cohort; label: string; n: number }[] = [
    { key: 'all', label: '全部', n: g.students.length },
    { key: 'repeat', label: '跨题反复', n: g.repeat.length },
    { key: 'same', label: '同一步同类错', n: studentIds(g.same).length },
    { key: 'prior', label: '以往也出现', n: new Set(prior.value.map(h => h.student_id)).size },
  ]
  return list.filter(o => o.n)
})
const pool = computed(() => cohortRows({ group: currentGroup.value, cohort: state.value.cohort }, prior.value))
const pair = computed(() => bestPair(pool.value, state.value.cohort === 'same'))
const rows = computed(() => {
  if (state.value.pair && pair.value) return pair.value.rows
  return state.value.question ? pool.value.filter(r => r.question_id === state.value.question) : pool.value
})
const questionsById = computed(() => new Map(props.questions.map(q => [q.questionId, q])))
const questionOptions = computed(() => {
  const choices = [...groupBy(pool.value, r => r.question_id)].map(([value, rs]) => ({ value, n: studentIds(rs).length }))
    .sort((a, b) => b.n - a.n).map(({ value, n }) =>
      ({ value, label: value + '　' + n + ' 人　' + (questionsById.value.get(value)?.primaryType ?? '') }))
  return [{ value: '', label: '全部 ' + choices.length + ' 道题' }, ...choices]
})
const people = computed(() => evidenceByStudent(rows.value, state.value.cohort === 'same'))
const person = computed(() => people.value[state.value.person])
const sides = computed(() => parent.value ? [] : facets(currentGroup.value, rows.value))
const isKind = computed(() => currentGroup.value.axis === 'kind')
const facetTitle = computed(() => isKind.value
  ? new Set(rows.value.map(r => r.question_id)).size === 1 ? '这题具体错在哪一步？' : '这种错误出现在哪一步？'
  : '这一步，怎么错的？')
const studentLabel = (id: number) => {
  const s = props.data.studentsById.get(id)!
  return classDisplayLabel(s.class_name) + '　' + s.student_name
}
const takeaway = computed(() => {
  const [a, b] = person.value?.rows ?? []
  if (!comparing.value || !a || !b || a.question_id === b.question_id) return ''
  if (a.kind !== b.kind) return '前两题的错法不同'
  if (!a.skill || !b.skill) return '同一错法，步骤关联不完整'
  return a.skill.key === b.skill.key ? '前两题都出现「' + a.kind + '」' : '前两题出错的关键步骤不同'
})
function reset(next: Partial<View>) {
  state.value = { ...original(), group: currentGroup.value, cohort: state.value.cohort, ...next }
  void nextTick(() => { if (body.value) body.value.scrollTop = 0 })
}
function narrow(g: Group) {
  parent.value = state.value
  const a = isKind.value ? g : currentGroup.value
  const b = isKind.value ? currentGroup.value : g
  reset({ cohort: 'all', group: { ...g, title: a.title + ' × ' + b.title, same: [], axis: 'pair' } })
}
function back() {
  if (parent.value) reset(parent.value)
  parent.value = undefined
}
function step(delta: number) {
  state.value.person = (state.value.person + delta + people.value.length) % people.value.length
  void nextTick(() => body.value?.querySelector('.person')?.scrollIntoView({ block: 'nearest' }))
}
function keydown(e: KeyboardEvent) {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.isComposing
    || (e.target instanceof Element && e.target.closest('input, select, textarea, [role=combobox], [contenteditable]'))) return
  const k = e.key.toLowerCase()
  if ((k === 'w' || k === 's') && people.value.length > 1) {
    e.preventDefault()
    step(k === 'w' ? -1 : 1)
  }
}
</script>

<template>
  <Sheet :open="open" @update:open="v => { if (open && !v) emit('close') }">
    <SheetContent class="finding-focus" :show-close="false" @keydown="keydown">
      <SheetHeader class="focus-head">
        <SheetTitle as="h2">{{ currentGroup.title }}</SheetTitle>
        <SheetDescription>涉及 {{ currentGroup.students.length }} 人、{{ currentGroup.questions.length }} 道题，共 {{ currentGroup.rows.length }} 次失误</SheetDescription>
        <AppIconButton class="dismiss" icon="close" label="关闭错因详情" @click="emit('close')" />
      </SheetHeader>
      <div ref="body" class="focus-body">
        <button v-if="parent" class="action" @click="back"><ArrowLeft :size="15" />返回{{ parent.group.axis === 'kind' ? '错误类型' : '关键步骤' }}详情</button>
        <div v-if="options.length > 1" class="cohort">
          <button v-for="opt in options" :key="opt.key" :aria-pressed="state.cohort === opt.key" @click="reset({ cohort: opt.key })">
            {{ opt.label }} {{ opt.n }} 人
          </button>
        </div>
        <p v-if="comparing" class="hint"><Repeat2 :size="15" />
          {{ state.cohort === 'same' || currentGroup.axis === 'pair' ? '同一个人在至少两道题的同一关键步骤犯了同一种错。'
            : isKind ? '同一学生至少两题有这种错误，步骤可能不同。' : '同一学生至少两题在这一步出错，错误类型可能不同。' }}
        </p>
        <p v-if="state.cohort === 'prior'">同册以往考试也出现过这一类型。下方显示本场作答。</p>
        <div v-if="pair" class="teaching line">
          <span>最值得对照的两道题　<b>{{ pair.questions.join(' 和 ') }}</b> 有 {{ pair.count }} 人两题都错在这里<template v-if="state.cohort !== 'same' && pair.same && pair.same !== pair.count">，其中 {{ pair.same }} 人错法相同</template>。</span>
          <button class="action" :aria-pressed="state.pair" @click="reset({ pair: !state.pair })">{{ state.pair ? '恢复全部' : '只看这两题' }} <ArrowRight :size="14" /></button>
        </div>
        <div v-if="!comparing && questionOptions.length > 2" class="question-filter">
          <span>按题看作答</span>
          <AppSelect v-select-input size="small" aria-label="按题看作答" :value="state.question" :options="questionOptions"
            @change="v => { if (typeof v === 'string') reset({ question: v }) }" />
        </div>
        <section v-if="sides.length" class="facets" :class="{ after: comparing }">
          <div class="line"><h4>{{ facetTitle }}</h4>
            <button v-if="sides.length > 3" class="action" :aria-expanded="state.expanded" @click="state.expanded = !state.expanded">
              {{ state.expanded ? '收起' : '全部 ' + sides.length + ' 项' }}<ChevronDown :size="15" />
            </button>
            <small v-else>点选查看组合</small>
          </div>
          <button v-for="(g, i) in sides.slice(0, state.expanded ? undefined : 3)" :key="i" class="facet" @click="narrow(g)">
            <span>{{ g.title }}</span><i><em :style="{ width: 100 * g.students.length / people.length + '%' }" /></i>
            <b>{{ g.students.length }} 人</b><ChevronRight :size="14" />
          </button>
        </section>
        <section v-if="person" class="person">
          <div class="line">
            <button class="action" :aria-expanded="state.roster" @click="state.roster = !state.roster">
              {{ state.roster ? '收起名单' : '查看名单' }}　{{ people.length }} 人 <ChevronDown :size="15" />
            </button>
            <div v-if="people.length > 1" class="pager">
              <AppIconButton size="small" label="上一位学生" title="上一位学生（W）" @click="step(-1)"><ChevronLeft :size="16" /></AppIconButton>
              {{ state.person + 1 }} / {{ people.length }} 人
              <AppIconButton size="small" label="下一位学生" title="下一位学生（S）" @click="step(1)"><ChevronRight :size="16" /></AppIconButton>
            </div>
          </div>
          <div v-if="state.roster" class="names">
            <button v-for="(p, i) in people" :key="p.id" :aria-pressed="state.person === i"
              @click="state.person = i; state.roster = false">{{ studentLabel(p.id) }}</button>
          </div>
          <p aria-live="polite"><b>{{ studentLabel(person.id) }}</b>　{{ person.questions }} 道题，{{ person.rows.length }} 次失误　<span>{{ takeaway }}</span></p>
          <article v-for="(r, index) in person.rows" :key="index">
            <div class="line">
              <h4>{{ r.question_id }}　{{ questionsById.get(r.question_id)?.primaryType }}</h4>
              <div class="pager">
                <button class="action" @click="emit('jump', r)">试题诊断 <ArrowRight :size="15" /></button>
                <AppIconButton label="看原卷" title="看原卷" size="small" @click="emit('answers', $event, currentGroup, rows, r)"><FileSearch :size="16" /></AppIconButton>
              </div>
            </div>
            <div class="sample">
              <header><template v-if="r.step !== null">第 {{ r.step + 1 }} 步　</template>{{ r.kind }}</header>
              <FindingComparison :fact="r" />
            </div>
          </article>
        </section>
      </div>
      <footer class="line"><small>含学生姓名，请勿直接外发</small><AppButton size="small" @click="emit('close')">完成</AppButton></footer>
    </SheetContent>
  </Sheet>
</template>

<style scoped src="./finding-focus.css"></style>
