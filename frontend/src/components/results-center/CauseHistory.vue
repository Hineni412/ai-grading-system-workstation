<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { causeApi, cohorts, type Selection, type Detail, type Attempt, type Cohort, type CauseRow, type Slot } from '../../api/cause-analysis'
import AppDialog from '../design-system/AppDialog.vue'
import { volume, stateName, trend, unique, textQuery, useCauseRead, questions, causeBranches, performanceTitle, displayName, readable } from './cause-workspace'
import RootCauseChain from '../knowledge-overview/RootCauseChain.vue'
import CauseAttempt from './CauseAttempt.vue'

const props = defineProps<{
  selection: Selection; detail: Detail; row: CauseRow; initial: Cohort; initialId?: number
  base?: string; subset?: number[]; title?: string; reading: boolean; book: number
}>()
const emit = defineEmits<{ close: []; paper: [e: Attempt, examName: string]; question: [qid: string]; reload: [] }>()
const group = ref(props.initial)
const query = ref('')
const uid = ref(props.initialId || 0)
const older = ref(true)
const focus = ref(0)
const list = ref<HTMLElement>()
const timeline = ref<HTMLElement>()
const skill = computed(() => props.selection.axis === 'skill')
const baseKey = ref(skill.value ? props.base || '' : '')
const related = ref(skill.value ? '' : props.base || '')
const trackingSkill = computed(() => related.value ? !skill.value : skill.value)
watch([uid, baseKey], () => { related.value = '' }, { flush: 'sync' })
const base = computed(() => props.detail.bases.find(n => n.key === baseKey.value))
const groups = computed(() => (Object.keys(cohorts) as Cohort[]).filter(g =>
  props.detail.groups[g]?.length && (skill.value || !['better', 'pending', 'absent', 'observed', 'completed'].includes(g))))
const { value: prior, busy: looking, error: priorError, reload: retryPrior } = useCauseRead(() => {
  const node = base.value
  if (older.value && node?.ids.length && props.book > 1) return signal => causeApi.bases(props.selection, node.key, signal)
})
const members = computed(() => {
  const ids = base.value?.ids ?? props.subset ?? props.detail.groups[group.value] ?? []
  const match = textQuery(query.value)
  return props.detail.members.filter(m => ids.includes(m.id) && textQuery(m.group + m.name).includes(match))
    .sort((a, b) => Number(prior.value?.ids.includes(b.id) ?? false) - Number(prior.value?.ids.includes(a.id) ?? false))
})
watch(members, list => {
  if (!list.some(m => m.id === uid.value)) uid.value = list[0]?.id || 0
}, { immediate: true })
const selectedStudent = computed(() => members.value.find(m => m.id === uid.value))
const branches = computed(() => causeBranches(props.detail, props.selection.session,
  props.detail.events.filter(e => e.uid === uid.value)))
const localCause = ref('')
watch([uid, baseKey, related], () => { localCause.value = '' }, { flush: 'sync' })
function chooseCause(key: string) {
  const foundation = props.detail.bases.find(b => b.key === key && b.ids.includes(uid.value))
  pickNode(foundation?.key || '')
  related.value = !skill.value && key ? key : ''
  localCause.value = skill.value && !foundation ? key : ''
  focus.value = 0
}
const { value: history, busy, error, reload } = useCauseRead(() => {
  const selected = selectedStudent.value
  const earlier = older.value
  const key = baseKey.value
  const other = related.value
  if (selected) return signal => causeApi.history(props.selection, selected.id, key, earlier, other, signal)
})
watch([uid, baseKey, older, related], () => {
  focus.value = 0
  nextTick(() => list.value?.querySelector('[aria-pressed=true]')?.scrollIntoView({ block: 'nearest' }))
})
watch(history, () => nextTick(() => {
  if (timeline.value) timeline.value.scrollLeft = timeline.value.scrollWidth
}))
function pickNode(key: string) {
  query.value = ''
  baseKey.value = key
}
function move(step: number) {
  const ids = members.value.map(m => m.id)
  if (ids.length) uid.value = ids[(ids.indexOf(uid.value) + ids.length + step) % ids.length]!
}
function keyboard(e: KeyboardEvent) {
  if (props.reading || e.ctrlKey || e.metaKey || e.altKey || (e.target as HTMLElement)?.closest('input,select,textarea')) return
  if (/^[ws]$/i.test(e.key)) { e.preventDefault(); move(e.key.toLowerCase() === 'w' ? -1 : 1) }
}
onMounted(() => window.addEventListener('keydown', keyboard))
onBeforeUnmount(() => window.removeEventListener('keydown', keyboard))
const slots = computed(() => (history.value?.slots ?? []).map(slot => {
  if (!localCause.value || slot.id !== props.selection.session) return slot
  const events = slot.events.filter(e => e.state === 'independent' && (e.cause_key || e.skill) === localCause.value)
  return { ...slot, events }
}))
const failures = computed(() => slots.value.filter(s => s.status === 'independent'))
const earliest = computed(() => failures.value.at(-1))
const contentBook = computed(() => volume(history.value?.content_volume ?? 0))
const previous = computed(() => slots.value.filter(s => s.older))
const oldLosses = computed(() => previous.value.filter(s => s.status === 'independent'))
const historyNote = computed(() => {
  if (!older.value || props.book <= 1) return ''
  if (oldLosses.value.length) return unique(oldLosses.value.map(s => volume(s.order))).join('、') + '曾失分 · 共 ' + oldLosses.value.length + ' 场'
  if (history.value?.warnings.length) return '旧册记录不完整'
  return ''
})
const repeatedPair = computed(() => {
  for (const pair of history.value?.patterns ?? []) {
    if (pair.exams < 2) continue
    const match = (e: Attempt) => e.state === 'independent' && (e.cause_key || e.skill) === pair.key
      && (e.kind ? (pair.mechanisms?.some(m => m.kind === e.kind) ?? (e.kind === pair.kind)) : e.action_confirmed)
    if (!slots.value[0]?.events.some(match)) continue
    const previous = slots.value.slice(1).find(s => s.events.some(match))
    if (previous) return { previous, match }
  }
  return null
})
const preview = computed(() => {
  if (focus.value) return slots.value.filter(s => s.id === focus.value)
  const seen = slots.value.filter(s => s.events.length)
  const now = slots.value[0]
  const first = now?.events.length ? now : seen[0]
  const other = now?.status === 'met' ? failures.value[0] : repeatedPair.value?.previous ?? earliest.value
  return unique([first, other !== first ? other : seen[1]].filter((s): s is Slot => !!s))
})
function examples(s: Slot) {
  if (focus.value) return s.events
  const hit = repeatedPair.value && s.events.find(repeatedPair.value.match)
  return [hit ?? s.events.find(e => e.state === s.status) ?? s.events[0]!]
}
function word(s: Slot) {
  if (s.status === 'independent') return questions(s.events.filter(e => e.state === s.status)).length + ' 问失分'
  if (s.status === 'unseen' && !trackingSkill.value) return '未见记录'
  return s.status === 'met' ? '完成' : stateName[s.status]
}
function brief(id: number) {
  const groups = props.detail.groups
  if (base.value) {
    const books = Object.entries(prior.value?.books ?? {}).filter(([, ids]) => ids.includes(id)).map(([n]) => volume(Number(n)))
    return books.length ? books.join('、') + '曾失分' : '本场基础步骤失分'
  }
  if (props.detail.reasons[id]) return stateName[props.detail.reasons[id]]
  return groups.better.includes(id) ? '本场改善' : groups.pending.includes(id) ? '待核对'
    : groups.again.includes(id) ? '跨场再错' : groups.repeat.includes(id) ? '本场跨题'
      : groups.all.includes(id) ? '本场失分' : groups.completed.includes(id) ? '本场完成'
        : skill.value ? '本场未观测' : '仅旧场记录'
}
</script>

<template>
  <AppDialog open :title="base ? '基础卡点' : '学生作答与跨册追溯'" width="wide" class="c4-dialog c4-history" @update:open="emit('close')">
    <div class="c4">
      <div class="c4-line c4-wrap">
        <b>{{ displayName(row) }}</b><span v-if="row.counts.all">{{ row.counts.all }} 人失分</span>
        <span v-if="readable(title)">{{ readable(title) }}</span>
        <button v-if="base && !props.base" class="c4-link" @click="pickNode('')">返回当前步骤</button>
        <span class="push">{{ selection.className || '全部班级' }} · {{ volume(book) || '本场' }}</span>
      </div>
      <div class="c4-roster">
        <aside>
          <select v-if="!base && !subset" v-model="group" aria-label="学生范围" @change="query = ''">
            <option v-for="g in groups" :key="g" :value="g">{{ cohorts[g] }} · {{ detail.groups[g].length }} 人</option>
          </select>
          <h3 v-else>涉及学生 <span v-if="members.length">{{ members.length }} 人</span></h3>
          <input v-model="query" type="search" aria-label="查找学生" placeholder="查找学生" />
          <div ref="list" class="c4-scroll">
            <button v-for="m in members" :key="m.id" class="c4-person app-choice-mark" :aria-pressed="m.id === uid" @click="uid = m.id">
              <b>{{ m.name }}</b><small>{{ m.group }} · {{ brief(m.id) }}</small>
            </button>
          </div>
        </aside>
        <section class="c4-scroll">
          <RootCauseChain v-if="selectedStudent" :title="performanceTitle(row, branches)" :branches="branches"
            :selected="baseKey || related || localCause" @select="chooseCause" @compare="chooseCause" />
          <div v-if="base && (prior?.ids.length || looking || priorError || prior?.warnings.length)" class="c4-found">
            <strong>{{ readable(base.name) }}</strong>
            <span v-if="prior?.ids.length">{{ prior.ids.length }} 人在更早册次有失分记录</span>
            <span v-else-if="looking">正在查阅旧册记录…</span>
            <button v-else-if="priorError" class="c4-link" @click="retryPrior">旧册读取失败，重试</button>
            <small v-if="prior?.warnings.length">{{ prior.warnings.join(' ') }}</small>
          </div>
          <template v-if="selectedStudent">
            <div class="c4-line c4-wrap">
              <b>{{ selectedStudent.group }} · {{ selectedStudent.name }}</b>
              <button aria-label="上一位学生" @click="move(-1)"><ChevronLeft :size="15" /></button>
              <button aria-label="下一位学生" @click="move(1)"><ChevronRight :size="15" /></button>
              <label v-if="book > 1" class="push"><input v-model="older" type="checkbox" /> 含更早册次</label>
            </div>
            <p v-if="busy">正在核对历次作答…</p>
            <p v-else-if="error">{{ error }} <button @click="reload">重试</button>
              <button v-if="older && book > 1" @click="older = false">仅看本册</button>
              <button @click="emit('reload')">刷新统计</button></p>
            <template v-else-if="history">
              <div class="c4-line c4-wrap c4-progress">
                <select v-if="Object.keys(history.related).length" v-model="related" aria-label="追溯角度">
                  <option value="">{{ skill ? '步骤' : '机制' }} · {{ readable(base?.name) || displayName(row) }}</option>
                  <option v-for="(name, key) in history.related" :key="key" :value="key">{{ skill ? '机制' : '步骤' }} · {{ readable(name) }}</option>
                </select>
                <b v-else>{{ readable(base?.name) || displayName(row) }}</b>
                <strong :class="slots[0]?.status === 'met' ? 'good' : 'warn'">{{ trend(slots, trackingSkill) }}</strong>
              </div>
              <div v-if="contentBook || historyNote" class="c4-line c4-wrap c4-origin">
                <span v-if="contentBook">教材归属 · {{ contentBook }}内容</span>
                <span v-if="historyNote">考试记录 · {{ historyNote }}</span>
              </div>
              <div v-for="p in history.patterns" :key="p.key + p.kind" class="c4-line c4-wrap">
                <strong>{{ volume(p.volume) }} · {{ p.name }}</strong>
                <span>{{ p.exams > 1 ? '跨场反复' : p.errors > 1 ? '同场多问' : '仅见一次' }}</span>
                <span>可核对 {{ p.observed }} 问，{{ p.exams }} 场共 {{ p.errors }} 问在这一步失分</span>
                <span v-for="m in p.mechanisms" :key="m.kind">{{ m.kind }} {{ m.errors }} 问</span>
                <span v-if="p.mechanisms && p.mechanisms.reduce((n, m) => n + m.errors, 0) < p.errors">部分失误机制待确认</span>
                <span v-if="!p.mechanisms?.length && p.kind">{{ p.kind }}</span>
              </div>
              <p v-if="history.candidates?.length" class="c4-soft">
                多个失分步骤有共同先修，尚无直接证据，可用基础题核对
                {{ history.candidates.map(p => volume(p.volume) + '·' + p.name).join('、') }}。
              </p>
              <div v-if="preview.length" ref="timeline" class="c4-time">
                <button v-for="slot in slots.filter(s => s.events.length).reverse()" :key="slot.id" :class="[slot.status, { early: slot.older }]"
                  :aria-pressed="focus === slot.id" :title="slot.name + ' ' + slot.date.slice(0,10)"
                  @click="focus = slot.id">
                  <small>{{ volume(slot.order) }} · {{ slot.id === selection.session ? '本场' : slot.name }}</small><i /><b>{{ word(slot) }}</b>
                </button>
              </div>
              <p v-if="earliest || history.warnings.length" class="c4-soft"><template v-if="earliest">所选范围最早失分在{{ volume(earliest.order) }} · {{ earliest.name }} {{ earliest.date.slice(0, 10) }}，共 {{ failures.length }} 场有失分。</template>
                {{ history.warnings.join(' ') }}</p>
              <div v-if="preview.length" class="c4-line"><h3>{{ focus ? '当场作答' : preview.length > 1 ? slots[0]?.status === 'met' ? '本场完成与上次失分' : '最近记录与最早失分' : '作答记录' }}</h3>
                <button v-if="focus" class="c4-link push" @click="focus = 0">返回对照</button>
              </div>
              <template v-for="s in preview" :key="s.id">
                <CauseAttempt v-for="(e, i) in examples(s)" :key="i" :item="e" :exam="s" :selection="selection" :current="s.id === selection.session"
                  @paper="emit('paper', $event, s.name)" @question="emit('question', $event)" />
                <button v-if="!focus && s.events.length > 1" class="c4-link" @click="focus = s.id">查看{{ s.id === selection.session ? '本场' : s.name }}全部 {{ questions(s.events).length }} 问 ›</button>
              </template>
            </template>
          </template>
        </section>
      </div>
    </div>
  </AppDialog>
</template>
