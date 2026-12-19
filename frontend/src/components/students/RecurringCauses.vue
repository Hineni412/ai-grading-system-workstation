<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { recurringCauses, type RecurringCauses } from '../../api/recurring-causes'
import { ApiError } from '../../api/errors'
import StatePanel from '../design-system/StatePanel.vue'

const props = defineProps<{ studentId: string; volumeId: string }>()
const books = ['', '七上', '七下', '八上', '八下', '九上', '九下']
const result = ref<RecurringCauses>()
const loading = ref(false)
const error = ref('')
const rows = computed(() => [
  ...(result.value?.cards ?? []).map(card => ({ title: card.name, card, patterns: card.patterns })),
  ...(result.value?.extra ?? []).map(item => ({ title: item.action, card: null, patterns: [item] })),
])
let current: AbortController | undefined
async function load() {
  current?.abort()
  const request = new AbortController()
  current = request
  loading.value = true
  error.value = ''
  result.value = undefined
  try {
    const data = await recurringCauses(props.studentId, props.volumeId, request.signal)
    if (!request.signal.aborted) result.value = data
  } catch (e) {
    if (!request.signal.aborted) {
      error.value = e instanceof ApiError && e.code.startsWith('cause_review_') ? e.message
        : '跨场记录暂时无法读取。'
    }
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
watch(() => [props.studentId, props.volumeId], () => load(), { immediate: true })
onBeforeUnmount(() => current?.abort())
</script>

<template>
  <section class="recurring" aria-label="跨场归并">
    <StatePanel v-if="error" kind="error" compact :title="error" retry-label="重新查看" @retry="load()" />
    <StatePanel v-if="!result && loading" kind="loading" title="正在核对本学期的作答…" />
    <template v-if="result">
      <header>
        <div aria-live="polite">
          <h3>本学期 {{ result.exams }} 场 · 标准动作 {{ result.cards.length }} 项
            <template v-if="result.cached"> · AI 补充 {{ result.extra.length }} 项</template>
          </h3>
          <p v-if="result.cached">已分析 {{ result.eligible_exams }} 场的 {{ result.inputs }} 条证据。AI 归纳仅供核对，不改变标准动作次数或成绩。</p>
          <p v-else-if="result.eligible_exams < 2">可核对的解答题独立失分不足两场，暂不调用 AI。</p>
          <p v-else>当前显示本地统计。下次整理错因和个人报告时，系统会自动归并跨场证据。</p>
          <p v-if="result.skipped || result.omitted">
            <span v-if="result.skipped">{{ result.skipped }} 场未纳入。 </span>
            <span v-if="result.omitted">受输入长度限制，{{ result.omitted }} 条未送给 AI。</span>
          </p>
        </div>
      </header>
      <StatePanel v-if="!rows.length" kind="empty" :title="result.cached ? '暂无两场证据支持的重复卡点' : '暂无跨场重复的标准动作'" />
      <div v-else class="recurring__records">
        <article v-for="(row, i) in rows" :key="i">
          <div>
            <h3>{{ row.title }}</h3>
            <template v-if="row.card">
              <p>{{ books[row.card.volume] }} {{ row.card.chapter }}</p>
              <p>{{ row.card.exams }} 场 · {{ row.card.observed }} 问中独立失分 {{ row.card.errors }} 问</p>
              <p v-for="(count, name) in row.card.mechanisms" :key="name">{{ name }} × {{ count }}</p>
            </template>
            <p v-else>AI 补充 · 未关联标准动作</p>
          </div>
          <div>
            <div v-for="(item, j) in row.patterns" :key="j" class="recurring__pattern">
              <strong>{{ item.writing ? '书写提醒' : 'AI 归纳' }} · {{ item.pattern }}</strong>
              <p v-for="(ref, k) in item.refs" :key="k">
                {{ ref.exam }} · {{ ref.q }} {{ ref.step }}　<q>{{ ref.quote }}</q>
              </p>
            </div>
            <details v-if="row.card" :open="!row.patterns.length">
              <summary>本地记录 · {{ row.card.errors }} 问</summary>
              <p>{{ row.card.sources.map(s => s.exam + ' ' + s.q).join('、') }}</p>
            </details>
          </div>
        </article>
      </div>
    </template>
  </section>
</template>

<style scoped>
.recurring { display: flex; flex-direction: column; height: 100%; min-height: 0; gap: var(--space-3); padding: var(--space-4); }
.recurring header { display: flex; align-items: center; justify-content: space-between; gap: var(--space-4); }
.recurring h3, .recurring p { margin: 0; line-height: 1.7; font-size: var(--font-size-dense); }
.recurring p { color: var(--color-text-secondary); }
.recurring__records { overflow: auto; border-block: 1px solid var(--color-border-default); }
.recurring article { display: grid; grid-template-columns: minmax(220px, 27%) 1fr; gap: var(--space-5); padding: var(--space-4); overflow-wrap: anywhere; }
.recurring article + article { border-top: 1px solid var(--color-border-subtle); }
.recurring__pattern + .recurring__pattern, .recurring__pattern + details { margin-top: var(--space-3); }
.recurring summary { cursor: pointer; font-size: var(--font-size-dense); color: var(--color-text-secondary); }
.recurring q { color: var(--color-text-primary); white-space: pre-wrap; }
</style>
