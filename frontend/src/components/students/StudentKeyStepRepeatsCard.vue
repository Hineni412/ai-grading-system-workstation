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

const NODE_W = 148
const NODE_H = 44
const COL = 192
const ROW = 62
const PAD_L = 16
const PAD_T = 34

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
const canvasSize = computed(() => ({
  width: PAD_L + (chains.value?.cols || 1) * COL,
  height: PAD_T + ((chains.value?.rows ?? 0) + 1) * ROW,
}))
const dividerLeft = computed(() => chains.value && chains.value.earlier_cols > 0
  ? PAD_L + chains.value.earlier_cols * COL - 12
  : null)

function nodeLeft(node: StuckChainNode): number { return PAD_L + node.col * COL }
function nodeTop(node: StuckChainNode): number { return PAD_T + node.row * ROW }

const edges = computed(() => {
  const byId = new Map(nodes.value.map((node) => [node.id, node]))
  return nodes.value.flatMap((node) => {
    const parent = node.parent === null ? undefined : byId.get(node.parent)
    if (!parent) return []
    const startX = nodeLeft(parent) + NODE_W
    const startY = nodeTop(parent) + NODE_H / 2
    const endY = nodeTop(node) + NODE_H / 2
    return [{
      id: node.id,
      tone: (node.n ?? 0) >= 2 ? 'red' : 'orange',
      points: `${startX},${startY} ${startX + 14},${startY} ${startX + 14},${endY} ${nodeLeft(node)},${endY}`,
    }]
  })
})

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
      <div class="key-step-chain" data-testid="key-step-chain">
        <div class="key-step-chain__direction" :style="{ width: `${Math.max(canvasSize.width, 360)}px` }" aria-hidden="true">
          <span>先学的内容</span><i class="key-step-chain__direction-line" /><i class="key-step-chain__direction-arrow" /><span>后学的内容</span>
        </div>
        <div class="key-step-chain__canvas" :style="{ width: `${canvasSize.width}px`, height: `${canvasSize.height}px` }">
          <svg class="key-step-chain__lines" :width="canvasSize.width" :height="canvasSize.height" aria-hidden="true">
            <marker
              v-for="tone in ['red', 'orange']"
              :id="`key-step-chain-arrow-${tone}`"
              :key="tone"
              markerUnits="userSpaceOnUse"
              markerWidth="9"
              markerHeight="9"
              refX="8"
              refY="4.5"
              orient="auto"
            ><path d="M1,1 L8,4.5 L1,8 Z" :class="`is-${tone}`" /></marker>
            <polyline
              v-for="edge in edges"
              :key="edge.id"
              :points="edge.points"
              :class="`is-${edge.tone}`"
              :marker-end="`url(#key-step-chain-arrow-${edge.tone})`"
            />
          </svg>
          <template v-if="dividerLeft !== null">
            <i class="key-step-chain__divider" :style="{ left: `${dividerLeft}px` }" />
            <span class="key-step-chain__zone is-earlier" :style="{ right: `${canvasSize.width - dividerLeft + 6}px` }">之前学期</span>
            <span class="key-step-chain__zone" :style="{ left: `${dividerLeft + 8}px` }">本学期</span>
          </template>
          <span v-else class="key-step-chain__zone" :style="{ left: `${PAD_L}px` }">本学期 · 这些链路没有连到之前学期</span>
          <button
            v-for="node in nodes"
            :key="node.id"
            type="button"
            class="key-step-chain__node"
            :class="[node.fails >= 2 ? 'is-red' : 'is-orange', { 'is-selected': selectedId === node.id }]"
            :style="{ left: `${nodeLeft(node)}px`, top: `${nodeTop(node)}px` }"
            :title="`${node.name} · 独立失分 ${node.fails} 次`"
            :aria-pressed="selectedId === node.id"
            :data-chain-key="node.key"
            @click="selectedId = selectedId === node.id ? null : node.id"
          >
            <span class="key-step-chain__name">{{ node.name }}</span>
            <span class="key-step-chain__count">×{{ node.fails }}</span>
          </button>
        </div>
      </div>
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
