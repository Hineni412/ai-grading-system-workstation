<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { value, type Axes, type Group, type Metric } from './finding-groups'

const props = defineProps<{ axes: Axes; pairs: Group[]; metric: Metric }>()
defineEmits<{ inspect: [group: Group] }>()
const short: Record<string, string> = {
  '常规计算/化简失误': '常规\n计算', '符号与变向失误': '符号\n变向', '漏项/漏乘/系数失误': '漏项\n漏乘',
  '代入/回代失误': '代入\n回代', '审题偏差/抄录错漏': '审题\n抄录', '思路/建模/辅助线受阻': '思路\n建模',
  '漏分类讨论/漏解': '分类\n漏解', '跳步/省略关键过程': '跳步\n省略', '书写/作图不规范': '书写\n作图',
  '缺少推理依据或前提': '缺少\n依据', '公式/运算法则错用': '公式\n法则', '漏判限制条件/未验根取舍': '限制\n取舍',
  '概念/定理混淆或误用': '概念\n定理', '图形/图象信息误读': '图象\n误读',
}
const unit = computed(() => props.metric === 'count' ? '次' : '人')
const grid = computed(() => {
  const cells = new Map<string, Map<string, Group>>()
  const kinds = new Set<string>()
  for (const pair of props.pairs) {
    const { skill, kind } = pair.rows[0]!
    const key = skill!.key
    if (!cells.has(key)) cells.set(key, new Map())
    cells.get(key)!.set(kind, pair)
    kinds.add(kind)
  }
  const order = (a: Group, b: Group) => value(b, props.metric) - value(a, props.metric)
  const columns = props.axes.kinds.filter(g => kinds.has(g.title)).sort(order)
  const rows = props.axes.skills.filter(g => cells.has(g.rows[0]!.skill!.key)).sort(order)
    .map(g => ({ group: g, cells: columns.map(c => cells.get(g.rows[0]!.skill!.key)?.get(c.title)) }))
  return { columns, rows }
})
const selected = ref<string>('')
watch(() => [props.pairs, props.metric], () => { selected.value = '' })
function hint(g: Group) { return g.title + '，' + value(g, props.metric) + ' ' + unit.value }
function tone(g: Group) {
  const fraction = value(g, props.metric) / value(props.pairs[0]!, props.metric)
  return {
    background: 'color-mix(in srgb, var(--color-accent) ' + (9 + 91 * fraction ** .75) + '%, var(--color-bg-surface))',
    color: fraction >= .5 ? 'white' : 'var(--color-text-primary)',
  }
}
</script>

<template>
  <section v-if="pairs.length" class="cross">
    <div class="intro">
      <span>{{ metric === 'repeat' ? '同一个人在至少两道题的同一步犯了同类错误' : '行是关键步骤，列是错误类型' }}，点数字看作答。</span>
      <span>少 <i v-for="n in 5" :key="n" :style="{ opacity: n / 5 }" /> 多　{{ unit }}</span>
    </div>
    <div class="scroll" tabindex="0" aria-label="交叉表，横向滚动查看更多错误类型">
      <table>
        <thead><tr>
          <th scope="col">关键步骤</th>
          <th v-for="g in grid.columns" :key="g.title" scope="col">
            <button :title="g.title" :aria-label="g.title" @click="$emit('inspect', g)">{{ short[g.title] ?? g.title }}</button>
          </th>
        </tr></thead>
        <tbody>
          <tr v-for="row in grid.rows" :key="row.group.rows[0]!.skill!.key">
            <th scope="row"><button @click="$emit('inspect', row.group)">{{ row.group.title }}</button></th>
            <td v-for="(g,j) in row.cells" :key="j">
              <button v-if="g" :style="tone(g)" :aria-label="hint(g)" :title="hint(g)"
                @mouseenter="selected = hint(g)" @focus="selected = hint(g)" @click="$emit('inspect', g)">{{ value(g, metric) }}</button>
              <span v-else>–</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p aria-live="polite">{{ selected || '本场最高　' + hint(pairs[0]!) }}</p>
    <small>本场有 {{ pairs.length }} 种符合条件的组合。只统计直接关联关键步骤的记录，同一学生可出现在多个格子。点击列名可查看该类型的全部记录。</small>
  </section>
  <p v-else>{{ metric === 'repeat' ? '没有同一步、同一类型的跨题反复。' : '没有直接关联关键步骤的失误，可在本场错因分布中查看错误类型。' }}</p>
</template>

<style scoped>
.cross { border: 1px solid var(--line); border-radius: var(--radius-panel); overflow: hidden; }
.intro, small, p { padding: var(--space-3) var(--space-4); font-size: var(--font-size-caption); color: var(--subtle); display: block; margin: 0; }
.intro { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); flex-wrap: wrap; }
i { display: inline-block; background: var(--tone); width: 15px; height: 10px; border-radius: 2px; margin-inline: 1px; }
.scroll { overflow: auto; max-height: 68vh; scrollbar-width: thin; }
table { border-collapse: separate; width: 100%; border-spacing: 0; font-size: var(--font-size-caption); }
th { position: sticky; background: var(--paper); font-weight: var(--font-weight-medium); text-align: center; }
thead th { top: 0; background: var(--color-bg-subtle); z-index: 2; white-space: pre-line; }
th:first-child { left: 0; text-align: left; width: 26%; min-width: 10rem; }
thead th:first-child { padding-left: var(--space-3); z-index: 3; }
button { width: 100%; min-height: 42px; padding: var(--space-1); text-align: inherit; border: 0; background: transparent; }
th:first-child button { padding-inline: var(--space-3); }
th button:hover, tr:has(td button:hover) th { color: var(--ink); background: var(--color-accent-subtle); }
td { height: 45px; padding: 2px; min-width: 45px; text-align: center; }
td button, td span { display: grid; place-items: center; width: 100%; height: 100%; border-radius: var(--radius-control); font-weight: var(--font-weight-semibold); }
td span { background: color-mix(in srgb, var(--line) 40%, var(--paper)); color: var(--color-border-strong); }
td button:hover { outline: 2px solid var(--ink); }
p { background: var(--color-accent-subtle); color: var(--ink); }
@container findings (max-width: 600px) {
  th:first-child { min-width: 7rem; width: 7rem; }
  th:first-child button { padding-inline: var(--space-1); }
}
</style>
