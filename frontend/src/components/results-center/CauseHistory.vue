<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { ChevronLeft, ChevronRight, Network } from '@lucide/vue'
import { causeApi, cohorts, type Selection, type Detail, type Attempt, type Cohort, type CauseRow, type Slot } from '../../api/cause-analysis'
import AppDialog from '../design-system/AppDialog.vue'
import { volume, stateName, trend, unique, textQuery, useCauseRead, questions } from './cause-workspace'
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
const baseKey = ref(props.base || '')
const skill = computed(() => props.selection.axis === 'skill')
const related = ref('')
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
const associated = computed(() => props.detail.bases.filter(n => n.ids.includes(uid.value)))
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
const slots = computed(() => history.value?.slots || [])
const failures = computed(() => slots.value.filter(s => s.status === 'independent'))
const earliest = computed(() => failures.value.at(-1))
const contentBook = computed(() => volume(history.value?.content_volume ?? 0))
const previous = computed(() => slots.value.filter(s => s.older))
const oldLosses = computed(() => previous.value.filter(s => s.status === 'independent'))
const historyNote = computed(() => {
  if (!older.value || props.book <= 1) return ''
  if (oldLosses.value.length) return unique(oldLosses.value.map(s => volume(s.order))).join('、') + '曾失分 · 共 ' + oldLosses.value.length + ' 场'
  if (history.value?.warnings.length) return '旧册记录不完整'
  if (!previous.value.length) return '暂无该生旧册考试'
  if (!previous.value.some(s => s.events.length)) return '旧册无对应记录'
  return '旧册未查到该项失分'
})
const preview = computed(() => {
  if (focus.value) return slots.value.filter(s => s.id === focus.value)
  const seen = slots.value.filter(s => s.events.length)
  const now = slots.value[0]
  const first = now?.events.length ? now : seen[0]
  const other = now?.status === 'met' ? failures.value[0] : earliest.value
  return unique([first, other !== first ? other : seen[1]].filter((s): s is Slot => !!s))
})
function examples(s: Slot) {
  return focus.value ? s.events : [s.events.find(e => e.state === s.status) ?? s.events[0]!]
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
    return books.length ? books.join('、') + '曾失分' : '本册共同失分'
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
        <b>{{ row.name }}</b><span>{{ row.counts.observed ? row.counts.all + ' 人本场' + (skill ? '独立失分' : '涉及') : '本场未观测' }}</span>
        <span v-if="title">{{ title }}</span>
        <button v-if="base && !props.base" class="c4-link" @click="pickNode('')">返回当前步骤</button>
        <span class="push">{{ selection.className || '全部班级' }} · {{ volume(book) || '本场' }}</span>
      </div>
      <div class="c4-roster" :class="{ 'with-bases': base }">
        <aside v-if="base">
          <h3><Network :size="16" /> 先修关系 <small>本册共同失分</small></h3>
          <div class="c4-scroll">
            <button v-for="node in detail.bases" :key="node.key" class="c4-node" :aria-pressed="node === base" @click="pickNode(node.key)">
              <span><small v-if="node.path.length > 1">经{{ node.path.slice(1).join(' → ') }}</small>
                <b>{{ node.name }}</b> <small v-if="volume(node.volume)">{{ volume(node.volume) }}内容</small></span>
              <strong>{{ node.observed ? node.ids.length + ' 人' : '待排查' }}</strong>
            </button>
          </div>
          <small>仅统计本册两步均有失分的学生。先修关系只提供排查方向。</small>
        </aside>
        <aside>
          <select v-if="!base && !subset" v-model="group" aria-label="学生范围" @change="query = ''">
            <option v-for="g in groups" :key="g" :value="g">{{ cohorts[g] }} · {{ detail.groups[g].length }} 人</option>
          </select>
          <h3 v-else>{{ base ? '共同失分' : '涉及学生' }} · {{ members.length }} 人</h3>
          <input v-model="query" type="search" aria-label="查找学生" placeholder="查找学生" />
          <div ref="list" class="c4-scroll">
            <button v-for="m in members" :key="m.id" class="c4-person" :aria-pressed="m.id === uid" @click="uid = m.id">
              <b>{{ m.name }}</b><small>{{ m.group }} · {{ brief(m.id) }}</small>
            </button>
            <p v-if="!members.length" class="c4-soft">暂无匹配学生</p>
          </div>
        </aside>
        <section class="c4-scroll">
          <div v-if="base" class="c4-found">
            <strong>{{ base.name }} · {{ base.ids.length ? base.ids.length + ' 人本册共同失分' : '前置知识，暂无共同失分证据' }}</strong>
            <span v-if="prior && prior.exams">{{ prior.ids.length ? '其中 ' + prior.ids.length + ' 人在更早册次有失分记录' : '尚未查到旧册同项失分' }} · 查阅 {{ prior.exams }} 场</span>
            <span v-else-if="prior">尚未查到可比的旧册考试</span>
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
                  <option value="">{{ skill ? '步骤' : '机制' }} · {{ base?.name || row.name }}</option>
                  <option v-for="(name, key) in history.related" :key="key" :value="key">{{ skill ? '机制' : '步骤' }} · {{ name }}</option>
                </select>
                <b v-else>{{ base?.name || row.name }}</b>
                <strong :class="slots[0]?.status === 'met' ? 'good' : 'warn'">{{ trend(slots, trackingSkill) }}</strong>
              </div>
              <div v-if="contentBook || historyNote" class="c4-line c4-wrap c4-origin">
                <span v-if="contentBook">教材归属 · {{ contentBook }}内容</span>
                <span v-if="historyNote">考试记录 · {{ historyNote }}</span>
              </div>
              <div ref="timeline" class="c4-time">
                <button v-for="slot in [...slots].reverse()" :key="slot.id" :class="[slot.status, { early: slot.older }]"
                  :disabled="!slot.events.length" :aria-pressed="focus === slot.id" :title="slot.name + ' ' + slot.date.slice(0,10)"
                  @click="focus = slot.id">
                  <small>{{ volume(slot.order) }} · {{ slot.id === selection.session ? '本场' : slot.name }}</small><i /><b>{{ word(slot) }}</b>
                </button>
              </div>
              <p class="c4-soft">{{ earliest ? '所选范围最早失分在' + volume(earliest.order) + ' · ' + earliest.name + ' ' + earliest.date.slice(0, 10) + '，共 ' + failures.length + ' 场有失分。' : '所选考试未查到失分记录。' }}
                {{ history.warnings.join(' ') }}</p>
              <div class="c4-line"><h3>{{ focus ? '当场作答' : preview.length > 1 ? slots[0]?.status === 'met' ? '本场完成与上次失分' : '最近记录与最早失分' : '作答记录' }}</h3>
                <button v-if="focus" class="c4-link push" @click="focus = 0">返回对照</button>
              </div>
              <template v-for="s in preview" :key="s.id">
                <CauseAttempt v-for="(e, i) in examples(s)" :key="i" :item="e" :exam="s" :current="s.id === selection.session"
                  @paper="emit('paper', $event, s.name)" @question="emit('question', $event)" />
                <button v-if="!focus && s.events.length > 1" class="c4-link" @click="focus = s.id">查看{{ s.id === selection.session ? '本场' : s.name }}全部 {{ questions(s.events).length }} 问 ›</button>
              </template>
              <div v-if="!base && !related && associated.length" class="c4-line c4-wrap c4-found">本册共同失分
                <button v-for="n in associated" :key="n.key" class="c4-link" @click="pickNode(n.key)">{{ n.name }} ›</button>
              </div>
            </template>
          </template>
          <p v-else-if="base">所选范围暂无共同失分记录。{{ base.observed ? '可切换其他节点查看。' : '尚无足够的实际作答证据。' }}</p>
        </section>
      </div>
    </div>
  </AppDialog>
</template>
