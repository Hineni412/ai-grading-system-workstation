<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight, ChevronDown, ChevronRight, FileText, Info, Repeat2, Tags, TrendingUp } from '@lucide/vue'
import {
  commonGoal, metrics, rank, studentIds, value,
  type Axes, type FindingScope, type Focus, type Group, type Metric,
} from './finding-groups'
import FindingMatrix from './FindingMatrix.vue'

const props = defineProps<{ data: FindingScope; axes: Axes; matrix: boolean; questionCount: number }>()
const emit = defineEmits<{ focus: [focus: Focus]; matrix: [] }>()
const metric = ref<Metric>('people')
const expanded = ref([false, false])
const unit = computed(() => metric.value === 'count' ? '次' : '人')
const base = computed(() => metric.value === 'count' ? props.data.facts.length : props.data.size)
const series = computed(() => props.axes.series)
const single = computed(() => props.axes.single)
const sameCount = computed(() => studentIds(series.value?.same ?? []).length)
const goal = computed(() => single.value && commonGoal(single.value))
const pairs = computed(() => rank(props.axes.pairs, metric.value))
const columns = computed(() => [props.axes.skills, props.axes.kinds].map((groups, i) => {
  const list = rank(groups, metric.value)
  const total = new Set(list.flatMap(g => metric.value === 'repeat' ? g.repeat : g.students)).size
  return { list, total, title: i ? '错误类型' : '关键步骤', suffix: i ? '类' : '项' }
}))
function inspect(group: Group, repeat = metric.value === 'repeat') {
  emit('focus', { group, cohort: repeat ? 'repeat' : 'all' })
}
function share(g: Group) {
  return base.value ? Number((value(g, metric.value) * 100 / base.value).toFixed(1)) + '%' : '—'
}
function questionTotal(g: Group) {
  if (metric.value !== 'repeat') return g.questions.length
  const members = new Set(g.repeat)
  return new Set(g.rows.filter(r => members.has(r.student_id)).map(r => r.question_id)).size
}
</script>

<template>
  <div class="distribution">
    <div class="toolbar">
      <span><b>{{ questionCount }}</b> 道题　共 <b>{{ data.size }}</b> 人，<b>{{ studentIds(data.facts).length }}</b> 人有明确错因，共 <b>{{ data.facts.length }}</b> 次</span>
      <div class="finding-switch" role="group" aria-label="统计方式">
        <button v-for="(name, key) in metrics" :key="key" :aria-pressed="metric === key"
          @click="metric = key; expanded = [false, false]">{{ name }}</button>
      </div>
    </div>
    <FindingMatrix v-if="matrix" :pairs="pairs" :metric="metric" :axes="axes" @inspect="inspect" />
    <template v-else>
      <div v-if="series || single" class="leads">
        <button v-if="series" class="lead" @click="inspect(series, true)">
          <span><Repeat2 :size="15" />串起来讲</span><strong>{{ series.title }}</strong>
          <div><b>{{ series.repeat.length }} 人</b>在多道题出错<template v-if="sameCount">，其中 <b>{{ sameCount }} 人</b>重复了同一种错法</template></div>
          <small>对照两题 <ArrowRight :size="15" /></small>
        </button>
        <button v-if="single" class="lead types" @click="inspect(single, false)">
          <span><FileText :size="15" />单题讲清</span><strong>{{ single.questions[0] }}　{{ single.title }}</strong>
          <div><b>{{ single.students.length }} 人</b>{{ goal ? '都错在「' + goal + '」这一步' : '出现这种错误，都集中在这一题' }}</div>
          <small>看作答 <ArrowRight :size="15" /></small>
        </button>
      </div>
      <div class="axes">
        <section v-for="(column, i) in columns" :key="column.title" class="axis" :class="{ types: i === 1 }">
          <header>
            <h3><component :is="i ? Tags : TrendingUp" :size="18" />{{ column.title }} <span>{{ column.list.length }} {{ column.suffix }}</span></h3>
            <small>{{ metric === 'repeat' ? '反复出错' : '涉及' }} {{ column.total }} 人</small>
          </header>
          <div class="scale">
            <span>{{ metric === 'people' ? '深色表示其中跨题反复的人数' : metric === 'repeat' ? '同一人至少两道题出现' : '每个独立失分步骤计一次' }}</span>
            <span>{{ metric === 'repeat' ? '反复人数' : metrics[metric] }}</span><span>占 {{ base }} {{ unit }}</span>
          </div>
          <button v-for="(g, j) in column.list.slice(0, expanded[i] ? undefined : 5)" :key="g.rows[0]!.skill?.key + ':' + g.title"
            class="ranking" :class="{ people: metric === 'people' }" aria-haspopup="dialog" @click="inspect(g)">
            <span class="number">{{ j + 1 }}</span><span>{{ g.title }}</span>
            <span class="count"><b>{{ value(g, metric) }}</b> {{ unit }}</span>
            <span class="share">{{ share(g) }}</span><ChevronRight :size="15" />
            <span class="track"><i :style="{ width: share(g) }"><em v-if="metric === 'people'" :style="{ width: 100 * g.repeat.length / g.students.length + '%' }" /></i></span>
            <small v-if="metric === 'people' && g.repeat.length">反复 {{ g.repeat.length }} 人</small>
          </button>
          <p v-if="!column.list.length">{{ i === 0 && !axes.skills.length ? '没有可直接关联的关键步骤' : '当前范围没有跨题反复的记录' }}</p>
          <button v-if="column.list.length > 5" class="more" :aria-expanded="expanded[i]" @click="expanded[i] = !expanded[i]">
            {{ expanded[i] ? '收起' : '查看全部 ' + column.list.length + ' ' + column.suffix }}<ChevronDown :size="15" />
          </button>
        </section>
      </div>
      <div class="coverage"><Info :size="15" /><span>
        <template v-if="axes.other.rows.length">{{ data.facts.length }} 次失误中，{{ data.facts.length - axes.other.rows.length }} 次能定位到关键步骤，
          <button @click="inspect(axes.other, false)">另 {{ axes.other.rows.length }} 次</button>仅计入错误类型。</template>
        空白、只知道未做完和原因未明的记录均已排除。
      </span></div>
      <section v-if="pairs.length" class="combos">
        <header><h3>{{ metric === 'repeat' ? '反复出现的步骤和错法' : '常见的步骤和错法' }}</h3>
          <button @click="emit('matrix')">查看交叉表 <ArrowRight :size="15" /></button>
        </header>
        <div class="combo"><span>关键步骤</span><span>错误类型</span><span>涉及题目</span><span>{{ metrics[metric] }}</span></div>
        <button v-for="g in pairs.slice(0, 3)" :key="g.title" class="combo" @click="inspect(g)">
          <span>{{ g.rows[0]!.skill!.label }}</span><span>{{ g.rows[0]!.kind }}</span>
          <span>{{ questionTotal(g) }} 道题</span><b>{{ value(g, metric) }} {{ unit }}</b><ChevronRight :size="15" />
        </button>
      </section>
    </template>
  </div>
</template>

<style scoped src="./finding-distribution.css"></style>
