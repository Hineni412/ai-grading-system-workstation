<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { computed, nextTick, ref } from 'vue'
import type { PaperReview, PaperItem, PaperGroup } from '../../api/paper-review'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { displayRate, dots, pct, quadrantNames } from './display'
const props = defineProps<{ review: PaperReview; cls: string }>()
type Filter = 'all' | 'suspect' | 'harder' | 'typical'
type Row = { kind: 'group'; value: PaperGroup } | { kind: 'item'; value: PaperItem }
const filter = ref<Filter>('all'), expanded = ref<string | null>(null), openGroups = ref(new Set<string>())
const groups = computed(() => new Map(props.review.groups.map(g => [g.id, g])))
const scroller = ref<HTMLElement | null>(null)
function selectFilter(next: Filter) {
  if (filter.value === next) return
  filter.value = next
  expanded.value = null
  if (scroller.value) scroller.value.scrollTop = 0
}

function moveFocus(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented) return
  if (!(event.target instanceof HTMLTableRowElement) || !scroller.value) return
  if (event.key === 'Escape' && expanded.value) {
    event.preventDefault()
    expanded.value = null
    return
  }
  if (!['ArrowUp', 'ArrowDown','Home','End'].includes(event.key)) return
  const items = Array.from(scroller.value.querySelectorAll<HTMLTableRowElement>('tr[aria-expanded]'))
  const current = items.indexOf(event.target)
  if (current < 0) return
  event.preventDefault()
  const index = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 :
    current + (event.key === 'ArrowUp' ? -1 : 1)
  const target = items[index]
  if (!target) return
  target.focus({ preventScroll: true })
  target.scrollIntoView({block:'nearest', inline:'nearest'})
}
const tabs: {id: Filter; label: string}[] = [{id:'all',label:'全部'}, {id:'suspect',label:'可疑'}, {id:'harder',label:'比预估难'}, {id:'typical',label:'暴露典型错误'}]
const count = computed(() => new Set(props.review.items.map(i => i.parent_id)).size)
function matches(item: PaperItem, key: Filter) {
  return key === 'all' || key === 'suspect' && item.quadrant === 'suspect' || key === 'harder' && item.pred_flag === 'harder'
    || key === 'typical' && item.typical_error != null
}
function tabCount(key: Filter) { return key === 'all' ? count.value : props.review.items.filter(i => matches(i,key)).length }
const rows = computed<Row[]>(() => {
  if (filter.value !== 'all') return props.review.items.filter(i => matches(i,filter.value)).map(value => ({kind:'item',value}))
  const result: Row[] = [], seen = new Set<string>()
  for (const item of props.review.items) {
    const group = groups.value.get(item.parent_id)
    if (!group) { result.push({kind:'item',value:item}); continue }
    if (seen.has(group.id)) continue
    seen.add(group.id)
    result.push({kind:'group',value:group})
    if (openGroups.value.has(group.id)) for (const part of props.review.items.filter(i => group.parts.includes(i.id))) result.push({kind:'item',value:part})
  }
  return result
})
function toggle(row: Row) {
  if (row.kind === 'item') { expanded.value = expanded.value === row.value.id ? null : row.value.id; return }
  const next = new Set(openGroups.value)
  if (next.has(row.value.id)) next.delete(row.value.id); else next.add(row.value.id)
  openGroups.value = next
}
function errorFor(row: Row) { return row.kind === 'group' ? row.value.top_error : row.value.typical_error }
function partLabel(parent: string, part: string) { return part.startsWith(parent) ? part.slice(parent.length) : part }
function errorText(row: Row) {
  const e = errorFor(row)
  if (!e) return ''
  return row.kind === 'group' && 'part_id' in e ? `${partLabel(row.value.id, e.part_id)} ${e.reason}` : e.reason
}
function errorGroups(errors: PaperItem['errors']) {
  const byCategory = new Map<string, {name: string; total: number; errors: PaperItem['errors']}>()
  for (const error of errors) {
    const name = error.category || '未分类'
    const group = byCategory.get(name) ?? {name, total: 0, errors: []}
    group.total += error.count
    group.errors.push(error)
    byCategory.set(name, group)
  }
  return [...byCategory.values()].sort((a, b) => b.total - a.total)
}
async function go(id: string) {
  filter.value = 'all'
  const item = props.review.items.find(i => i.id === id)
  const parent = item?.parent_id ?? id
  if (groups.value.has(parent)) openGroups.value = new Set([...openGroups.value,parent])
  expanded.value = item?.id ?? null
  await nextTick()
  const element = document.getElementById(`pr-row-${id}`)
  element?.scrollIntoView({behavior:preferredScrollBehavior(),block:'start'})
  element?.focus({preventScroll:true})
}
defineExpose({go})
</script>
<template>
  <section class="pr-card pr-table-card">
    <header><h2>逐题评价</h2>
      <AppHelpTooltip label="逐题指标说明">
        <ul>
          <li><b>题型</b>　按整题的主题型，小问随整题。</li>
          <li><b>得分率</b>　整题按小问分值加权。条上的刻度是各班得分率。</li>
          <li><b>预估难度</b>　取题库难度。小问优先取已关联的小问，其次按小问顺序对应，仍缺难度时取整题值。</li>
        </ul>
      </AppHelpTooltip>
      <span class="pr-hint">全部 {{ count }} 题（{{ review.items.length }} 个小问）</span></header>
    <nav class="pr-filters" aria-label="逐题筛选"><button v-for="tab in tabs" :key="tab.id" :class="{on:filter===tab.id}" :aria-pressed="filter===tab.id" @click="selectFilter(tab.id)">{{ tab.label }} <small>{{ tabCount(tab.id) }}</small></button></nav>
    <div ref="scroller" class="pr-table-scroll" @keydown="moveFocus"><table aria-label="逐题评价，方向键切换题目，回车展开或收起">
      <colgroup><col class="pr-col-id" /><col class="pr-col-type" /><col class="pr-col-rate" /><col class="pr-col-disc" /><col class="pr-col-category" /><col class="pr-col-prediction" /><col /></colgroup>
      <thead><tr>
        <th scope="col">题号</th>
        <th scope="col">题型</th>
        <th scope="col">得分率</th>
        <th scope="col">区分度</th>
        <th scope="col">类别</th>
        <th scope="col">预估难度</th>
        <th scope="col">错法</th>
      </tr></thead>
      <TransitionGroup tag="tbody" name="fx-disclosure"><template v-for="row in rows" :key="row.value.id">
        <tr class="fx-disclosure-row" :id="`pr-row-${row.value.id}`" :class="{'pr-group-row':row.kind==='group','pr-part-row':row.kind==='item' && row.value.id!==row.value.parent_id}" tabindex="0" :aria-expanded="row.kind==='group' ? openGroups.has(row.value.id) : expanded===row.value.id" @click="toggle(row)" @keydown.enter.prevent="toggle(row)" @keydown.space.prevent="toggle(row)">
          <td><div class="fx-disclosure-cell"><span v-if="row.kind==='group'" class="pr-question-id">{{ openGroups.has(row.value.id) ? '▾' : '▸' }} <b>{{ row.value.id }}</b><small>{{ row.value.parts.length }}小问</small><i v-if="row.value.flagged" class="pr-red-dot" title="有小问需要注意"></i></span><span v-else>{{ row.value.id }}</span></div></td>
          <td class="pr-question-type"><div class="fx-disclosure-cell">{{ row.value.type_names.join('、') || '暂无题型' }}</div></td>
          <td><div class="fx-disclosure-cell"><div class="pr-rate"><span class="pr-bar"><i :style="{width:`${(displayRate(row.value,cls)??0)*100}%`}"></i><b v-for="(rate,name) in row.value.class_rates" v-show="rate!=null" :key="name" :style="{left:`${(rate??0)*100}%`}" :title="`${name}：${pct(rate)}`"></b></span><span>{{ pct(displayRate(row.value,cls)) }}</span></div></div></td>
          <td><div class="fx-disclosure-cell"><span v-if="row.value.r_rest != null" class="pr-dots" :title="String(row.value.r_rest)"><i v-for="n in 4" :key="n" :class="{filled:n<=dots(row.value.r_rest)}"></i></span><small>{{ row.value.r_rest?.toFixed(2) ?? '数据不足' }}</small></div></td>
          <td><div class="fx-disclosure-cell"><span class="pr-quad" :class="row.value.quadrant">{{ quadrantNames[row.value.quadrant] }}</span></div></td>
          <td :title="row.kind==='item' ? row.value.predicted_source : '整题难度'"><div class="fx-disclosure-cell"><span v-if="row.value.pred_flag==='harder'" class="red">↑ 比预估难</span><span v-else-if="row.value.pred_flag==='easier'" class="amber">↓ 比预估容易</span><small v-else>{{ row.value.predicted_difficulty?.toFixed(1) ?? '暂无' }}</small></div></td>
          <td class="pr-err-cell"><div class="fx-disclosure-cell"><span v-if="errorFor(row)" class="red pr-err-text" :title="`⚠ ${errorFor(row)?.count}人 ${errorText(row)}`">⚠ {{ errorFor(row)?.count }}人 <QuestionHtmlBlock :text="errorText(row)" inline wrap /></span><span v-else class="pr-hint">—</span></div></td>
        </tr>
        <tr v-if="row.kind==='item' && expanded===row.value.id" class="pr-detail-row fx-disclosure-row"><td colspan="7"><div class="fx-disclosure-cell"><div class="pr-item-detail question-surface">
          <div>
            <header class="question-heading">
              <h3 class="question-number">{{ row.value.id }} · 题干</h3>
              <span class="question-meta">得分率 {{ pct(displayRate(row.value, cls)) }}</span>
              <div v-if="row.value.answer" class="question-actions">
                <QuestionAnswerPreview caption="答案" :title="`${row.value.id} · 逐题评价`" :question="{ question_text: row.value.stem, answer_text: row.value.answer }" />
              </div>
            </header>
            <QuestionContentRenderer :fallback="row.value.stem" typeset-text />
            <p class="pr-hint">预估难度 {{ row.value.predicted_difficulty?.toFixed(1) ?? '暂无' }} · {{ row.value.predicted_source }}</p>
          </div>
          <div class="pr-detail-errors"><h3>已保存错法（前 5 条）</h3><template v-if="row.value.errors.length"><section class="pr-err-group" v-for="group in errorGroups(row.value.errors)" :key="group.name"><h4><span class="pr-chip pr-cat">{{ group.name }}</span><span class="pr-err-total">共 {{ group.total }} 人次</span></h4><ol><li v-for="(error,i) in group.errors" :key="i"><b>{{ error.count }}人</b> <QuestionHtmlBlock :text="error.reason" inline wrap /></li></ol></section></template><p v-else class="pr-hint">本项没有已保存的错法。</p><template v-if="row.value.distractors"><h3>选项分布</h3><p v-for="(n,key) in row.value.distractors.counts" :key="key">{{ key }}：{{ n }}人</p><p>{{ row.value.distractors.note }}</p></template></div></div></div></td></tr>
      </template><tr key="empty" v-if="!rows.length"><td colspan="7" class="pr-empty">
        没有符合条件的评分项。
        <AppButton v-if="filter !== 'all'" size="small" @click="selectFilter('all')">查看全部题目</AppButton>
      </td></tr></TransitionGroup>
    </table></div>
  </section>
</template>
