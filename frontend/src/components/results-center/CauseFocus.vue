<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft, ArrowUpRight, Check, ChevronLeft, ChevronRight, Network, Plus, Users } from '@lucide/vue'
import { cohorts, type Attempt, type CauseRow, type Cohort, type Detail, type Exam, type Selection } from '../../api/cause-analysis'
import { casesOf, compare, people, questions, volume, type Case } from './cause-workspace'
import CauseAttempt from './CauseAttempt.vue'

const props = defineProps<{
  selection: Selection; row: CauseRow; detail: Detail; exams: Exam[]; question: string; drill: string
  picked: string[]; covered: number[]; blocked: boolean
}>()
const emit = defineEmits<{
  drill: [id: string]; filter: [q: string]; pick: [item: Case]; flip: [key: string]; paper: [e: Attempt]
  question: [id: string]; roster: [group: Cohort, id?: number, base?: string, subset?: number[], title?: string]
}>()
const skill = computed(() => props.selection.axis === 'skill')
const current = computed(() => props.detail.events.filter(e => e.exam === props.selection.session && e.state === 'independent'))
const cases = computed(() => casesOf(current.value))
const chosen = computed(() => cases.value.find(c => c.id === props.drill))
const visible = computed(() => cases.value.filter(c => !props.question || c.events.some(e => e.q === props.question)))
const scoped = (c: Case) => c.events.filter(e => !props.question || e.q === props.question)
const unknown = computed(() => people(current.value.filter(e => !e.kind && (!props.question || e.q === props.question))))
const foot = computed(() => props.detail.bases.filter(n => n.ids.length).slice(0, 2))
const why = ref(false)
const pos = ref(0)
const mode = ref<Cohort>('all')
const groupOptions = computed(() => (['again', 'repeat', 'all'] as Cohort[]).filter(g => props.detail.groups[g].length))
watch(() => [props.detail, props.question, props.drill], () => {
  pos.value = 0
  why.value = false
  mode.value = groupOptions.value[0] || (props.detail.groups.better.length ? 'better' : 'history')
}, { immediate: true })
const records = computed(() => {
  if (chosen.value) return scoped(chosen.value)
  if (props.question) return current.value.filter(e => e.q === props.question)
  return props.detail.events
})
const ids = computed(() => chosen.value || props.question ? people(records.value) : props.detail.groups[mode.value])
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
  return compare(records.value, id, props.selection.session, mode.value === 'again' && !chosen.value)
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
  if (e.key === 'Escape' && why.value) { why.value = false; e.preventDefault() }
}
function roster() {
  if (chosen.value || props.question) emit('roster', 'all', person.value?.id, '', ids.value, chosen.value?.title || props.question)
  else emit('roster', props.detail.groups.all.length ? 'all' : mode.value, person.value?.id)
}
function caption(c: Case) {
  if (props.picked.includes(c.id)) return '已选讲评'
  return '选入讲评' + (props.picked.length ? ' · 新增 ' + people(scoped(c)).filter(id => !props.covered.includes(id)).length + ' 人' : '')
}
onMounted(() => window.addEventListener('keydown', keydown))
onBeforeUnmount(() => window.removeEventListener('keydown', keydown))
</script>

<template>
  <div class="c4-focus">
    <template v-if="chosen">
      <div class="c4-line"><button class="c4-link" @click="emit('drill', '')"><ArrowLeft :size="15" /> 返回{{ row.name }}</button>
        <button class="c4-link push" @click="why = !why">归并依据</button></div>
      <div class="c4-line c4-title"><h2>{{ chosen.title }}</h2>
        <button class="c4-btn push" :aria-pressed="picked.includes(chosen.id)" @click="emit('pick', chosen)">{{ caption(chosen) }}</button></div>
      <p v-if="why" class="c4-found">{{ chosen.pattern ? (chosen.skill ? '核对了相同的关键步骤、失误机制和具体偏差。' : '同一操作和具体偏差，含局部失误。只有独立失分计入关键步骤。') : '仅在同一计分小问、同一步骤按已保存的具体表现归组，未跨题推断。' }}
        {{ chosen.name ? chosen.name + ' · ' : '' }}{{ chosen.kind }}。展开作答来源可核对判定点与原步骤。</p>
      <div class="c4-line c4-wrap"><b>出错小问</b>
        <button v-for="q in questions(chosen.events)" :key="q" class="c4-chip" :aria-pressed="question === q" @click="emit('filter', question === q ? '' : q)">
          {{ q }} · {{ people(chosen.events.filter(e => e.q === q)).length }}
        </button><button class="c4-link push" @click="roster">名单 {{ ids.length }} 人</button>
      </div>
      <p v-if="chosen.pattern" class="c4-soft">讲评提示　对照参考步骤，找出“{{ chosen.pattern }}”发生在哪一行。</p>
    </template>
    <template v-else>
      <div class="c4-line c4-title"><h2>{{ row.name }}</h2>
        <button class="c4-link push" @click="roster"><Users :size="16" /> 学生名单 ›</button></div>
      <div class="c4-line c4-soft c4-wrap">
        <span v-if="question">{{ question }} · {{ ids.length }} 人</span>
        <span v-else>{{ skill && volume(row.volume) ? volume(row.volume) + '内容 · ' : '' }}{{ row.counts.observed
          ? '本场 ' + row.counts.all + ' 人' + (skill ? '独立失分' : '涉及') : '本场未观测' }}{{ visible.length ? ' · ' + visible.length + ' 组错法' : '' }}</span>
        <button v-if="question" class="c4-link push" @click="emit('filter', '')">返回整卷对照</button>
        <template v-else-if="skill">
          <button v-if="row.counts.pending" class="c4-link push" @click="emit('roster', 'pending')">待核对 {{ row.counts.pending }} 人</button>
          <button v-if="row.counts.absent" class="c4-link push" @click="emit('roster', 'absent')">未观测 {{ row.counts.absent }} 人</button>
          <button v-if="row.counts.observed" class="c4-link push" @click="emit('roster', 'observed')">观测 {{ row.counts.observed }} 人</button>
        </template>
      </div>
      <p v-if="!question" class="c4-soft">{{ row.comparable ? (skill ? '同一学生、同一步骤' : '同一学生有机制证据') + ' · 可比 ' + row.comparable + ' 场' : '暂无可比记录' }}</p>
      <div class="c4-cases">
        <div class="c4-case c4-soft"><span>本场错法</span><span>对应{{ skill ? '失误机制' : '关键步骤' }}</span><span>人数</span></div>
        <div v-for="c in visible" :key="c.id" class="c4-case">
          <button :title="c.title" @click="emit('drill', c.id)"><strong v-if="!question && questions(c.events).length > 1" class="c4-key">跨 {{ questions(c.events).length }} 问　</strong>{{ c.title }}</button>
          <button class="c4-link" :title="skill ? c.kind : c.name" :disabled="!skill && !c.skill" @click="emit('flip', skill ? c.kind : c.skill)">
            <span>{{ skill ? c.kind : c.name || (c.pattern ? '含局部失误' : '未定位步骤') }}</span><ArrowUpRight v-if="skill || c.skill" :size="13" />
          </button>
          <button @click="emit('roster', 'all', undefined, '', people(scoped(c)), c.title)">{{ people(scoped(c)).length }}</button>
          <button class="c4-add" :aria-pressed="picked.includes(c.id)" :aria-label="caption(c) + ' · ' + c.title" :title="caption(c)" @click="emit('pick', c)">
            <Check v-if="picked.includes(c.id)" :size="15" /><Plus v-else :size="15" />
          </button>
        </div>
        <div v-if="unknown.length" class="c4-case c4-soft"><span>仅确认本步失分</span><span>原因未明</span>
          <button @click="emit('roster', 'all', undefined, '', unknown, '仅确认本步失分')">{{ unknown.length }}</button></div>
        <p v-if="!visible.length && !unknown.length" class="c4-soft">{{ row.counts.observed ? '本场未见该步骤的独立失分。' : '本场没有可确认的独立操作，可从名单查看原因。' }}</p>
      </div>
      <div v-if="skill && !question && row.counts.all && detail.bases.length" class="c4-line c4-found">
        <b><Network :size="15" /> 基础卡点</b><small>本册共同失分</small>
        <button v-for="n in foot" :key="n.key" class="c4-base" :title="n.name" @click="emit('roster', 'all', undefined, n.key)">
          <span>{{ n.name }}</span><b>{{ n.ids.length }} 人</b>
        </button>
        <small v-if="!foot.length">暂无共同失分</small>
        <button class="c4-link push" @click="emit('roster', 'all', undefined, detail.bases[0]!.key)">看链路 ›</button>
      </div>
    </template>
    <div v-if="person" class="c4-compare">
      <div class="c4-line"><h3>{{ question ? '本题作答' : '同一学生作答' }}</h3><small>{{ person.group }} · {{ person.name }}</small>
        <button class="c4-link push" @click="emit('roster', 'history', person.id)">各场记录 ›</button>
      </div>
      <div class="c4-line">
        <div v-if="!chosen && !question && groupOptions.length" class="c4-seg mini">
          <button v-for="g in groupOptions" :key="g" :aria-pressed="mode === g" @click="mode = g; pos = 0">{{ g === 'all' ? '本场' : cohorts[g] }} {{ row.counts[g] }}</button>
        </div>
        <button v-if="chosen && question" class="c4-link" @click="emit('filter', '')">返回跨题对照</button>
        <div class="c4-line push"><button aria-label="上一位学生 (W)" @click="move(-1)"><ChevronLeft :size="16" /></button>
          <small>{{ pos + 1 }} / {{ ids.length }}</small>
          <button aria-label="下一位学生 (S)" @click="move(1)"><ChevronRight :size="16" /></button>
        </div>
      </div>
      <div v-if="chosen && comparison" class="c4-pair">
        <small>同一学生的两个角度</small><small>本场失分</small><small>此前失分</small>
        <span>步骤 · {{ chosen.name }}</span><b>{{ comparison[0] }} 问</b><b>{{ comparison[1] !== null ? comparison[1] + ' 场' : '—' }}</b>
        <span>机制 · {{ chosen.kind }}</span><b>{{ comparison[2] }} 问</b><b>{{ comparison[3] !== null ? comparison[3] + ' 场' : '—' }}</b>
      </div>
      <CauseAttempt v-for="(e, i) in examples" :key="i" :item="e" :exam="exams.find(x => x.id === e.exam)"
        :current="e.exam === selection.session" @paper="emit('paper', $event)" @question="emit('question', $event)" />
      <div class="c4-line"><span class="c4-soft">{{ relation }}</span>
        <button class="c4-link push" @click="emit('roster', mode, person.id, '', chosen || question ? ids : undefined)">跨册追溯 ›</button>
      </div>
    </div>
  </div>
</template>
