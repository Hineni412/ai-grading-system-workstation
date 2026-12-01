<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  fetchStudentKeyStepRepeats,
  type KeyStepRepeatItem,
  type StudentKeyStepRepeats,
} from '../../api/students'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StuckChainGraph, { type StuckChainGraphNode } from '../knowledge-overview/StuckChainGraph.vue'
import BankQuestionSheet from './BankQuestionSheet.vue'
import EvidencePreviewDialog from './EvidencePreviewDialog.vue'
import StuckChainEvidenceBlock from './StuckChainEvidenceBlock.vue'
import { presetWrongQuestionBook } from '../../features/training/paper-selection-session'
import { studentStuckChainTarget } from '../../features/student-stuck-chain/dialog'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'

const route = useRoute()
const router = useRouter()
const curriculumScope = useCurriculumScopeStore()

const target = studentStuckChainTarget
const studentId = computed(() => target.value?.studentId ?? '')
const keyStep = computed(() => target.value?.keyStep ?? '')
const open = computed(() => target.value !== null)

const data = ref<StudentKeyStepRepeats | null>(null)
const loadState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const singlesOpen = ref(false)
const openSingleKey = ref('')
const selectedId = ref<number | null>(null)
const highlightKey = ref('')
const preview = ref<{ url: string; label: string } | null>(null)
const questionId = ref<number | null>(null)
let controller: AbortController | null = null

const student = computed(() => data.value?.student ?? null)
const singleRows = computed(() => [...(data.value?.singles ?? [])]
  .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')))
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

function itemKey(item: KeyStepRepeatItem): string {
  return `${item.session_id}|${item.question_id}|${item.step_id}`
}

function applyTargetKey(): void {
  const key = keyStep.value
  if (!key || !data.value) return
  const name = [...data.value.repeated, ...data.value.singles].find((entry) => entry.key === key)?.name
  const node = nodes.value.find((entry) => entry.key === key)
    ?? nodes.value.find((entry) => name !== undefined && entry.name === name)
  if (node) {
    selectedId.value = node.id
    openSingleKey.value = ''
  } else if (singleRows.value.some((entry) => entry.key === key)) {
    singlesOpen.value = true
    openSingleKey.value = key
  }
  highlightKey.value = key
}

function toggleSingle(key: string): void {
  openSingleKey.value = openSingleKey.value === key ? '' : key
}

async function load(): Promise<void> {
  controller?.abort()
  if (!studentId.value || !curriculumScope.selectedVolumeId) {
    data.value = null
    loadState.value = 'idle'
    return
  }
  controller = new AbortController()
  const active = controller
  loadState.value = 'loading'
  try {
    const response = await fetchStudentKeyStepRepeats(
      studentId.value,
      curriculumScope.selectedVolumeId,
      active.signal,
    )
    if (active.signal.aborted) return
    data.value = response
    selectedId.value = null
    openSingleKey.value = ''
    singlesOpen.value = false
    highlightKey.value = ''
    loadState.value = 'ready'
    applyTargetKey()
  } catch {
    if (!active.signal.aborted) {
      data.value = null
      loadState.value = 'error'
    }
  }
}

function openWrongBook(): void {
  const current = student.value
  if (!current) return
  presetWrongQuestionBook({ studentId: String(current.id), classId: current.class_name })
  target.value = null
  void router.push({ name: 'training', query: { mode: 'setup' } })
}

watch([studentId, () => curriculumScope.selectedVolumeId], load)
watch(keyStep, applyTargetKey)
watch(() => route.fullPath, () => {
  if (target.value) target.value = null
})
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <AppDialog
    :open="open"
    :title="student ? `${student.name} · 卡点链路` : '卡点链路'"
    class="student-stuck-chain-dialog"
    @update:open="(value: boolean) => { if (!value) target = null }"
  >
    <template #header-extra>
      <span v-if="student" class="student-stuck-chain__who">{{ student.student_code }} · {{ student.class_name || '未分班' }}</span>
    </template>
    <StatePanel
      v-if="!curriculumScope.selectedVolumeId"
      kind="empty"
      title="请先在左侧选择教学学期"
    />
    <StatePanel
      v-else-if="loadState === 'loading'"
      kind="loading"
      title="正在读取卡点链路…"
    />
    <StatePanel
      v-else-if="loadState === 'error'"
      kind="error"
      title="卡点链路暂时无法读取。请检查服务后重试。"
      retry-label="重新加载"
      @retry="load"
    />
    <section v-else-if="data" class="student-stuck-chain" data-testid="student-stuck-chain-dialog">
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
      <template v-if="nodes.length">
        <StuckChainGraph
          :nodes="graphNodes"
          :cols="chains?.cols ?? 0"
          :rows="chains?.rows ?? 0"
          :earlier-cols="chains?.earlier_cols ?? 0"
          :selected-id="selectedId"
          @select="selectedId = $event"
        />
        <template v-if="selected">
          <div class="key-step-card__row is-highlighted" data-testid="key-step-chain-detail">
            <span class="key-step-card__name">{{ selected.name }}</span>
            <span class="key-step-card__stat">独立失分 {{ selected.fails }} 次 · 做到 {{ selected.mets }} 次</span>
          </div>
          <div class="key-step-card__evidence-list">
            <StuckChainEvidenceBlock
              v-for="item in selected.items"
              :key="itemKey(item)"
              :item="item"
              :student-name="student?.name ?? ''"
              @preview="preview = $event"
              @question="questionId = $event"
            />
          </div>
        </template>
        <p v-else class="key-step-card__empty">点节点查看失分的小问、阅卷说明和作答图像。</p>
      </template>
      <p v-else class="key-step-card__empty">暂无反复卡点</p>
      <div v-if="singleRows.length" class="key-step-card__singles">
        <button :aria-expanded="singlesOpen" type="button" class="key-step-card__toggle app-disclosure app-disclosure--caret" @click="singlesOpen = !singlesOpen">
          只失分 1 次的关键步骤（{{ singleRows.length }}）证据不足
        </button>
        <Transition name="fx-disclosure">
          <div v-if="singlesOpen">
            <div
              v-for="entry in singleRows"
              :key="entry.key"
              class="key-step-card__row is-single"
              :class="{ 'is-highlighted': highlightKey === entry.key }"
            >
              <button :aria-expanded="openSingleKey === entry.key" type="button" class="key-step-card__single-head app-disclosure app-disclosure--row" @click="toggleSingle(entry.key)">
                <span class="key-step-card__name">{{ entry.name }}</span>
                <span class="key-step-card__stat">独立失分 1 次 {{ openSingleKey === entry.key ? '▾' : '▸' }}</span>
              </button>
              <Transition name="fx-disclosure">
                <div v-if="openSingleKey === entry.key" class="key-step-card__evidence-list">
                  <StuckChainEvidenceBlock
                    v-for="item in entry.items"
                    :key="itemKey(item)"
                    :item="item"
                    :student-name="student?.name ?? ''"
                    @preview="preview = $event"
                    @question="questionId = $event"
                  />
                </div>
              </Transition>
            </div>
          </div>
        </Transition>
      </div>
    </section>
    <template v-if="route.name !== 'training'" #footer>
      <AppButton :disabled="!student || !curriculumScope.selectedVolumeId" @click="openWrongBook">导出错题本</AppButton>
    </template>
  </AppDialog>
  <EvidencePreviewDialog :preview="preview" @close="preview = null" />
  <BankQuestionSheet :question-id="questionId" @close="questionId = null" />
</template>

<style scoped src="./student-stuck-chain-dialog.css"></style>

<style>
.app-dialog.student-stuck-chain-dialog { width: min(1120px, calc(100vw - 2 * var(--space-5))); }
.student-stuck-chain__who { color: var(--color-text-secondary); font-size: var(--font-size-dense); }
</style>
