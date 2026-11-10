<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import {
  fetchStudentKeyStepRepeats,
  type KeyStepRepeat,
  type KeyStepRepeatItem,
  type StudentKeyStepRepeats,
  type StuckChainNode,
} from '../../api/students'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StuckChainGraph, { type StuckChainGraphNode } from '../knowledge-overview/StuckChainGraph.vue'

const props = defineProps<{
  studentId: number | string
  curriculumVolumeId: string
  onlyDeducted: boolean
  pageSize: number
  jumpMessage: string
}>()
const emit = defineEmits<{
  jump: [payload: { sessionId: number; questionId: string; key: string; stepId: string; page: number | null }]
}>()

const route = useRoute()
const data = ref<StudentKeyStepRepeats | null>(null)
const singlesOpen = ref(false)
const highlightKey = ref('')
const selectedId = ref<number | null>(null)
let controller: AbortController | null = null

const singleRows = computed(() => [...(data.value?.singles ?? [])]
  .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')))
const queryKey = computed(() => typeof route.query.keyStep === 'string' ? route.query.keyStep : '')

const chains = computed(() => data.value?.chains ?? null)
const nodes = computed(() => chains.value?.nodes ?? [])
const selected = computed(() => nodes.value.find((node) => node.id === selectedId.value) ?? null)
const graphNodes = computed<StuckChainGraphNode[]>(() => nodes.value.map((node) => ({
  id: node.id,
  key: node.key,
  name: node.name,
  parent: node.parent,
  col: node.col,
  row: node.row,
  tone: node.fails >= 2 ? 'red' : 'orange',
  edgeTone: (node.n ?? 0) >= 2 ? 'red' : 'orange',
  badge: `×${node.fails}`,
  title: `${node.name} · 独立失分 ${node.fails} 次`,
})))

function shortSessionName(name: string): string {
  return name.replace(/学情反馈$/, '') || name
}

function itemLabel(item: KeyStepRepeatItem): string {
  return `${shortSessionName(item.session_name)} ${item.question_id.replace('(P', '(')}`
}

function jumpToItem(entry: KeyStepRepeat | StuckChainNode, item: KeyStepRepeatItem): void {
  emit('jump', {
    sessionId: item.session_id,
    questionId: item.question_id,
    key: entry.key,
    stepId: item.step_id,
    page: item.evidence_page,
  })
}

function applyQueryKey(): void {
  const key = queryKey.value
  if (!key || !data.value) return
  const name = [...data.value.repeated, ...data.value.singles].find((entry) => entry.key === key)?.name
  const node = nodes.value.find((entry) => entry.key === key)
    ?? nodes.value.find((entry) => name !== undefined && entry.name === name)
  if (node) selectedId.value = node.id
  else if (singleRows.value.some((entry) => entry.key === key)) singlesOpen.value = true
  highlightKey.value = key
}

async function load(): Promise<void> {
  controller?.abort()
  if (!props.curriculumVolumeId) {
    data.value = null
    return
  }
  controller = new AbortController()
  const active = controller
  try {
    const response = await fetchStudentKeyStepRepeats(
      props.studentId,
      props.curriculumVolumeId,
      { onlyDeducted: props.onlyDeducted, pageSize: props.pageSize },
      active.signal,
    )
    if (active.signal.aborted) return
    data.value = response
    selectedId.value = null
    applyQueryKey()
  } catch {
    if (!active.signal.aborted) data.value = null
  }
}

watch(() => [props.studentId, props.curriculumVolumeId, props.onlyDeducted, props.pageSize], load)
watch(queryKey, applyQueryKey)
onMounted(load)
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <section v-if="data" class="key-step-card" data-testid="key-step-repeats-card">
    <header class="key-step-card__head">
      <strong>反复卡点</strong>
      <small>同一项在 ≥2 道小问独立失分（本学期）</small>
      <template v-if="nodes.length">
        <span class="key-step-card__legend"><i class="is-red" />反复失分</span>
        <span class="key-step-card__legend"><i class="is-orange" />失分 1 次</span>
        <AppHelpTooltip label="连线说明">
          <p>每个节点是一个关键步骤或知识点。箭头从先学的内容指向和它在同一步骤里一起失分的后学内容，线上的次数按小问计。</p>
          <p>连线只表示两项内容在同一步里一起用到，不代表失分原因；请点节点对照下方的阅卷说明判断。</p>
          <p>被多条链路共用的内容在每条链路里各画一次。</p>
        </AppHelpTooltip>
      </template>
    </header>
    <p v-if="jumpMessage" class="key-step-card__jump-message" role="status">{{ jumpMessage }}</p>
    <template v-if="nodes.length">
      <StuckChainGraph
        :nodes="graphNodes"
        :cols="chains?.cols ?? 0"
        :rows="chains?.rows ?? 0"
        :earlier-cols="chains?.earlier_cols ?? 0"
        :selected-id="selectedId"
        @select="selectedId = $event"
      />
      <div v-if="selected" class="key-step-card__row is-highlighted" data-testid="key-step-chain-detail">
        <span class="key-step-card__name">{{ selected.name }}</span>
        <span class="key-step-card__stat">独立失分 {{ selected.fails }} 次 · 做到 {{ selected.mets }} 次</span>
        <span class="key-step-card__items">
          <button
            v-for="item in selected.items"
            :key="`${item.session_id}|${item.question_id}|${item.step_id}`"
            type="button"
            class="key-step-card__tag"
            :title="`${item.goal}${item.reason ? '：' + item.reason : ''}`"
            @click="jumpToItem(selected, item)"
          >{{ itemLabel(item) }}</button>
        </span>
      </div>
      <p v-else class="key-step-card__empty">点节点查看失分的小问，再点小问定位到下方的阅卷说明。</p>
    </template>
    <p v-else class="key-step-card__empty">暂无反复卡点</p>
    <div v-if="singleRows.length" class="key-step-card__singles">
      <button type="button" class="key-step-card__toggle" @click="singlesOpen = !singlesOpen">
        只失分 1 次的关键步骤（{{ singleRows.length }}）证据不足 {{ singlesOpen ? '▾' : '▸' }}
      </button>
      <template v-if="singlesOpen">
        <div
          v-for="entry in singleRows"
          :key="entry.key"
          class="key-step-card__row is-single"
          :class="{ 'is-highlighted': highlightKey === entry.key }"
        >
          <span class="key-step-card__name">{{ entry.name }}</span>
          <span class="key-step-card__stat">独立失分 1 次</span>
          <span class="key-step-card__items">
            <button
              v-for="item in entry.items"
              :key="`${item.session_id}|${item.question_id}|${item.step_id}`"
              type="button"
              class="key-step-card__tag"
              :title="`${item.goal}${item.reason ? '：' + item.reason : ''}`"
              @click="jumpToItem(entry, item)"
            >{{ itemLabel(item) }}</button>
          </span>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped src="./student-key-step-repeats-card.css"></style>
