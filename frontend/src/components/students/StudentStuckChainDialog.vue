<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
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
import { formatClassName } from '../../utils/class-label'
import { vContentChange } from '../../lib/utils'
import { moveInList } from '../../features/training/list-navigation'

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
const selection = ref<{ kind: 'chain'; id: number } | { kind: 'single'; key: string } | null>(null)
const directory = ref<HTMLElement | null>(null)
const evidenceList = ref<HTMLElement | null>(null)
const singlesId = useId()
const preview = ref<{ url: string; label: string } | null>(null)
const questionId = ref<number | null>(null)
let controller: AbortController | null = null

const student = computed(() => data.value?.student ?? null)
const singleRows = computed(() => [...(data.value?.singles ?? [])]
  .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')))
const chains = computed(() => data.value?.chains ?? null)
const nodes = computed(() => chains.value?.nodes ?? [])
const selectedId = computed(() => selection.value?.kind === 'chain' ? selection.value.id : null)
const selectedSingleKey = computed(() => selection.value?.kind === 'single' ? selection.value.key : '')
const selected = computed(() => nodes.value.find(node => node.id === selectedId.value)
  ?? singleRows.value.find(entry => entry.key === selectedSingleKey.value))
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
  if (loadState.value !== 'ready' || !data.value) return
  const single = singleRows.value.find(entry => entry.key === key)
  const name = data.value.repeated.find(entry => entry.key === key)?.name ?? single?.name
  const node = nodes.value.find(entry => entry.key === key)
    ?? nodes.value.find(entry => entry.name === name)
    ?? (single ? undefined : nodes.value[0])
  if (node) {
    selectChain(node.id)
  } else {
    const entry = single ?? singleRows.value[0]
    if (entry) {
      singlesOpen.value = true
      selectSingle(entry.key)
    }
  }
  if (key) void nextTick(() => {
    directory.value?.querySelector('button[aria-pressed="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  })
}

function selectChain(id: number | null): void {
  if (id !== null) selection.value = { kind: 'chain', id }
}

function selectSingle(key: string): void {
  if (key !== selectedSingleKey.value) selection.value = { kind: 'single', key }
}

async function load(): Promise<void> {
  controller?.abort()
  data.value = null
  selection.value = null
  singlesOpen.value = false
  preview.value = null
  questionId.value = null
  if (!studentId.value || !curriculumScope.selectedVolumeId) {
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
watch(selected, () => { if (evidenceList.value) evidenceList.value.scrollTop = 0 }, { flush: 'post' })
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
      <span v-if="student" class="student-stuck-chain__who">{{ formatClassName(student.class_name) }} · 学号 {{ student.student_code }}</span>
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
    <StatePanel v-else-if="data && !selected" kind="empty" compact title="本学期暂无独立失分的关键步骤或知识点" />
    <section v-else-if="selected" class="student-stuck-chain" data-testid="student-stuck-chain-dialog">
      <div class="student-stuck-chain__navigation">
        <header class="student-stuck-chain__head">
          <div class="student-stuck-chain__heading">
            <h3>反复卡点</h3>
            <AppHelpTooltip v-if="nodes.length" label="连线说明">
              <p>每个节点是一个关键步骤或知识点。箭头从先学的内容指向和它在同一步里一起失分的后学内容，线上的次数按小问计。</p>
              <p>连线表示共同失分。点击节点可对照阅卷说明判断原因。被多条链路共用的内容会分别画在每条链路中。</p>
            </AppHelpTooltip>
          </div>
          <p>{{ nodes.length ? '同一项在本学期至少 2 道小问独立失分' : '本学期暂无反复卡点' }}</p>
        </header>
        <div ref="directory" class="student-stuck-chain__scroll">
          <template v-if="nodes.length">
            <div class="student-stuck-chain__legend">
              <span><i class="is-red" aria-hidden="true" />反复失分</span>
              <span><i aria-hidden="true" />失分 1 次</span>
            </div>
            <StuckChainGraph
              :nodes="graphNodes"
              :cols="chains?.cols ?? 0"
              :earlier-cols="chains?.earlier_cols ?? 0"
              :selected-id="selectedId"
              @select="selectChain"
            />
          </template>
          <div v-if="singleRows.length" class="student-stuck-chain__singles" :class="{ 'has-chain': nodes.length }">
            <button type="button" class="student-stuck-chain__toggle app-disclosure app-disclosure--caret"
              :aria-expanded="singlesOpen" :aria-controls="singlesId" @click="singlesOpen = !singlesOpen">
              只失分 1 次的关键步骤 <span>{{ singleRows.length }} 项</span>
            </button>
            <ul v-show="singlesOpen" :id="singlesId" @keydown="moveInList($event, '.student-stuck-chain__single')">
              <li v-for="entry in singleRows" :key="entry.key">
                <button type="button" class="student-stuck-chain__single" :aria-pressed="selectedSingleKey === entry.key"
                  @click="selectSingle(entry.key)">{{ entry.name }}</button>
              </li>
            </ul>
          </div>
        </div>
      </div>
      <section class="student-stuck-chain__detail" aria-label="失分作答">
        <header class="student-stuck-chain__head" aria-live="polite" data-testid="key-step-chain-detail">
          <p>失分作答</p>
          <h3>{{ selected.name }}</h3>
          <p class="student-stuck-chain__counts">独立失分 <b>{{ selected.fails }}</b> 次 <span>做到 <b>{{ selected.mets }}</b> 次</span></p>
        </header>
        <div ref="evidenceList" v-content-change="selected.key" class="student-stuck-chain__scroll">
          <StatePanel v-if="!selected.items.length" compact kind="empty" title="这一项暂无可查看的作答" />
          <div class="student-stuck-chain__evidence">
            <StuckChainEvidenceBlock
              v-for="item in selected.items"
              :key="itemKey(item)"
              :item="item"
              :student-name="student?.name ?? ''"
              @preview="preview = $event"
              @question="questionId = $event"
            />
          </div>
        </div>
      </section>
    </section>
    <template v-if="route.name !== 'training'" #footer>
      <AppButton :disabled="!student || !curriculumScope.selectedVolumeId" @click="openWrongBook">去出错题本</AppButton>
    </template>
  </AppDialog>
  <EvidencePreviewDialog :preview="preview" @close="preview = null" />
  <BankQuestionSheet :question-id="questionId" @close="questionId = null" />
</template>

<style scoped src="./student-stuck-chain-dialog.css"></style>

<style>
.app-dialog.student-stuck-chain-dialog:has(.student-stuck-chain) {
  width: min(1240px, calc(100vw - 2 * var(--space-5)));
  height: min(780px, calc(100dvh - 2 * var(--space-7)));
}
.student-stuck-chain-dialog:has(.student-stuck-chain) > .app-dialog__body { overflow: hidden; padding: 0; }
.student-stuck-chain__who { color: var(--color-text-secondary); font-size: var(--font-size-dense); }

@media (max-width: 820px) {
  .student-stuck-chain-dialog:has(.student-stuck-chain) > .app-dialog__body { overflow: auto; }
}
</style>
