<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowUpRight, ChevronLeft, ChevronRight, Users } from '@lucide/vue'
import { cohorts, type Attempt, type CauseRow, type Cohort, type Detail, type Exam, type Selection } from '../../api/cause-analysis'
import { casesOf, compare, people, questions, causeBranches, performanceTitle, readable, displayName, type Case } from './cause-workspace'
import RootCauseChain from '../knowledge-overview/RootCauseChain.vue'
import CauseAttempt from './CauseAttempt.vue'

const props = defineProps<{
  selection: Selection; row: CauseRow; detail: Detail; exams: Exam[]; question: string; drill: string
  blocked: boolean
}>()
const emit = defineEmits<{
  drill: [id: string]; filter: [q: string]; flip: [key: string]; paper: [e: Attempt]
  question: [id: string]; roster: [group: Cohort, id?: number, base?: string, subset?: number[], title?: string]
}>()
const skill = computed(() => props.selection.axis === 'skill')
const current = computed(() => props.detail.events.filter(e => e.exam === props.selection.session && e.state === 'independent'))
const cases = computed(() => casesOf(current.value))
const chosen = computed(() => cases.value.find(c => c.id === props.drill))
const visible = computed(() => cases.value.filter(c => !props.question || c.events.some(e => e.q === props.question)))
const scoped = (c: Case) => c.events.filter(e => !props.question || e.q === props.question)
const unknown = computed(() => people(current.value.filter(e => !e.kind && (!props.question || e.q === props.question))))
const branch = ref('')
const branches = computed(() => causeBranches(props.detail, props.selection.session,
  chosen.value ? scoped(chosen.value) : current.value.filter(e => !props.question || e.q === props.question)))
const activeBranch = computed(() => branches.value.find(b => b.id === branch.value))
function selectBranch(key: string) {
  branch.value = key
  pos.value = 0
  mode.value = 'all'
}
function compareBranch(key: string) {
  const repeats = branches.value.find(b => b.id === key)?.hits.filter(e => e.repeated) ?? []
  const hit = repeats.find(e => e.uid === person.value?.id) ?? repeats[0]
  const base = props.detail.bases.find(b => b.key === key && hit && b.ids.includes(hit.uid))
  if (hit) emit('roster', 'history', hit.uid, skill.value ? base?.key : key)
}
const why = ref(false)
const pos = ref(0)
const mode = ref<Cohort>('all')
const groupOptions = computed(() => (['all', 'again', 'repeat'] as Cohort[]).filter(g => props.detail.groups[g].length))
watch(() => [props.detail, props.question, props.drill], () => {
  branch.value = ''
  pos.value = 0
  why.value = false
  mode.value = groupOptions.value[0] || (props.detail.groups.better.length ? 'better' : 'history')
}, { immediate: true })
const records = computed(() => {
  if (activeBranch.value) return activeBranch.value.hits
  if (chosen.value) return scoped(chosen.value)
  if (props.question) return current.value.filter(e => e.q === props.question)
  return props.detail.events
})
const ids = computed(() => chosen.value || props.question || activeBranch.value ? people(records.value) : props.detail.groups[mode.value])
const person = computed(() => props.detail.members.find(m => m.id === ids.value[pos.value]))
const comparison = computed(() => chosen.value?.skill && chosen.value.events.find(e => e.uid === person.value?.id)?.comparison)
const examples = computed(() => {
  const id = person.value?.id
  if (!id) return []
  if (mode.value === 'better' && !chosen.value && !props.question) {
    const events = records.value.filter(r => r.uid === id)
    return [events.find(e => e.state === 'met'), events.find(e => e.state === 'independent')].filter((e): e is Attempt => !!e)
  }
  if (mode.value === 'history' && !chosen.value && !props.question) return records.value.filter(e => e.uid === id && e.state === 'independent').slice(0, 2)
  const items = compare(records.value, id, props.selection.session, mode.value === 'again' && !chosen.value)
  return chosen.value || mode.value !== 'all' ? items : items.slice(0, 1)
})
const relation = computed(() => {
  const [a, b] = examples.value
  if (!a || !b) return ''
  if (a.state === 'met') return '本场完成 · 上次失分'
  if (skill.value) return '同一步骤 · ' + (!a.kind || !b.kind ? '机制待确认' : a.kind === b.kind ? '机制相同' : '机制不同')
  return '同一机制 · ' + (!a.skill || !b.skill ? '步骤待确认' : a.skill === b.skill ? '步骤相同' : '步骤不同')
})
function move(n: number) {
  if (ids.value.length) pos.value = (pos.value + ids.value.length + n) % ids.value.length
}
function keydown(e: KeyboardEvent) {
  if (props.blocked || e.altKey || e.ctrlKey || e.metaKey || (e.target as HTMLElement).closest('input,select,textarea')) return
  if (/^[ws]$/i.test(e.key)) { move(e.key.toLowerCase() === 'w' ? -1 : 1); e.preventDefault() }
  if (e.key === 'Escape' && (why.value || branch.value)) {
    if (why.value) why.value = false
    else selectBranch('')
    e.preventDefault()
  }
}
function roster() {
  if (chosen.value || props.question || activeBranch.value) emit('roster', 'all', person.value?.id, '', ids.value, chosen.value?.title || props.question)
  else emit('roster', props.detail.groups.all.length ? 'all' : mode.value, person.value?.id)
}
onMounted(() => window.addEventListener('keydown', keydown))
onBeforeUnmount(() => window.removeEventListener('keydown', keydown))
</script>

<template>
  <div class="c4-focus">
    <template v-if="chosen">
      <div class="c4-line"><button class="c4-link" @click="emit('drill', '')"><ArrowLeft :size="15" /> 返回{{ displayName(row) }}</button>
        <button v-if="skill ? chosen.kind : chosen.skill" class="c4-link push" @click="emit('flip', skill ? chosen.kind : chosen.skill)">
          定位{{ skill ? '错误类型' : '关键步骤' }}<ArrowUpRight :size="15" />
        </button>
        <button class="c4-link" @click="why = !why">归并依据</button></div>
      <div class="c4-line c4-title"><h2>{{ readable(chosen.title) || chosen.kind }}</h2></div>
      <p v-if="why" class="c4-found">{{ chosen.skill ? '按相同关键步骤和失误机制归组。具体错法见各次作答。' : '只在同一小问、同一步骤内按实际表现归组。' }}
        {{ readable(chosen.name) }} {{ chosen.kind }}</p>
      <div class="c4-line c4-wrap"><b>出错小问</b>
        <button v-for="q in questions(chosen.events)" :key="q" class="c4-chip" :aria-pressed="question === q" @click="emit('filter', question === q ? '' : q)">
          {{ q }} · {{ people(chosen.events.filter(e => e.q === q)).length }}
        </button><button class="c4-link push" @click="roster">名单 {{ ids.length }} 人</button>
      </div>
    </template>
    <template v-else>
      <div class="c4-line c4-title"><h2>{{ displayName(row) }}</h2>
        <button class="c4-link push" @click="roster"><Users :size="16" /> 学生名单 ›</button></div>
      <div v-if="visible.length || question" class="c4-line c4-filters">
        <small>{{ skill ? '错误类型' : '关键步骤' }}</small>
        <button v-if="question" class="c4-chip" aria-pressed="true" @click="emit('filter', '')">{{ question }} · 全部题号</button>
        <span v-for="c in visible" :key="c.id" class="c4-line">
          <button class="c4-chip" :title="readable(c.title)" @click="emit('drill', c.id)">
            {{ (skill ? c.kind : readable(c.name)) || readable(c.title) }}
            <span v-if="skill && c.events[0]?.cause_key !== c.skill && c.events[0]?.cause_name"> · {{ readable(c.events[0].cause_name) }}</span>{{ people(scoped(c)).length }} 人
          </button>
          <button v-if="skill ? c.kind : c.skill" class="c4-link" :aria-label="'交叉定位' + (skill ? c.kind : readable(c.name))"
            @click="emit('flip', skill ? c.kind : c.skill)"><ArrowUpRight :size="15" /></button>
        </span>
        <button v-if="unknown.length" class="c4-link" @click="emit('roster', 'all', undefined, '', unknown, '仅确认本步失分')">
          仅确认本步失分 {{ unknown.length }} 人
        </button>
      </div>
    </template>
    <RootCauseChain :title="performanceTitle(row, branches)" :branches="branches"
      :selected="branch" @select="selectBranch" @compare="compareBranch" />
    <div v-if="person" class="c4-compare">
      <div class="c4-line c4-wrap">
        <h3>{{ person.name }}</h3><small>{{ person.group }}</small>
        <button class="c4-link" @click="emit('roster', 'history', person.id)">各场记录 ›</button>
        <div v-if="!chosen && !question && !activeBranch && groupOptions.length > 1" class="c4-seg mini">
          <button v-for="g in groupOptions" :key="g" :aria-pressed="mode === g" @click="mode = g; pos = 0">{{ g === 'all' ? '本场' : cohorts[g] }} {{ row.counts[g] }}</button>
        </div>
        <button v-if="chosen && question" class="c4-link" @click="emit('filter', '')">返回跨题对照</button>
        <div v-if="ids.length > 1" class="c4-line push"><button aria-label="上一位学生 (W)" @click="move(-1)"><ChevronLeft :size="16" /></button>
          <small>{{ pos + 1 }} / {{ ids.length }}</small>
          <button aria-label="下一位学生 (S)" @click="move(1)"><ChevronRight :size="16" /></button>
        </div>
      </div>
      <CauseAttempt v-for="(e, i) in examples" :key="i" :item="e" :exam="exams.find(x => x.id === e.exam)"
        :selection="selection" :current="e.exam === selection.session" @paper="emit('paper', $event)" @question="emit('question', $event)" />
      <div v-if="chosen && comparison && (comparison[1] || comparison[3])" class="c4-pair">
        <small>同一学生的两个角度</small><small>本场失分</small><small>此前失分</small>
        <span>步骤 · {{ readable(chosen.name) }}</span><b>{{ comparison[0] }} 问</b><b>{{ comparison[1] ? comparison[1] + ' 场' : '' }}</b>
        <span>机制 · {{ chosen.kind }}</span><b>{{ comparison[2] }} 问</b><b>{{ comparison[3] ? comparison[3] + ' 场' : '' }}</b>
      </div>
      <div class="c4-line"><span class="c4-soft">{{ relation }}</span>
        <button class="c4-link push" @click="emit('roster', mode, person.id, '', chosen || question ? ids : undefined)">跨册追溯 ›</button>
      </div>
    </div>
  </div>
</template>
