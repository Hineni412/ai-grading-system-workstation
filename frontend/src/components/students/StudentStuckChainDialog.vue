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
import StatePanel from '../design-system/StatePanel.vue'
import StepTraceGraph from '../knowledge-overview/StepTraceGraph.vue'
import { rate } from '../knowledge-overview/step-trace'
import type { LossSource } from '../../api/step-diagnosis'
import BankQuestionSheet from './BankQuestionSheet.vue'
import EvidencePreviewDialog from './EvidencePreviewDialog.vue'
import StuckChainEvidenceBlock from './StuckChainEvidenceBlock.vue'
import RecurringCauses from './RecurringCauses.vue'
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
const acrossExams = ref(false)
const volumeId = computed(() => target.value?.volumeId || curriculumScope.selectedVolumeId)
const root = ref('')
const picked = ref('')
const directory = ref<HTMLElement | null>(null)
const evidenceList = ref<HTMLElement | null>(null)
const singlesId = useId()
const preview = ref<{ url: string; label: string } | null>(null)
const questionId = ref<number | null>(null)
let controller: AbortController | null = null

const student = computed(() => data.value?.student ?? null)
const singleRows = computed(() => [...(data.value?.singles ?? [])]
  .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')))
const repeated = computed(() => data.value?.repeated ?? [])
const trace = computed(() => data.value?.trace)
const sources = ref<LossSource[]>()
function chooseCause(key: string, evidence?: LossSource[]) {
  picked.value = key
  sources.value = evidence
}
const selected = computed(() => {
  const saved = [...repeated.value, ...singleRows.value].find(entry => entry.key === picked.value)
  const node = trace.value?.nodes[picked.value]
  if (!node) return saved
  const items = saved?.items ?? data.value?.completed?.[node.key] ?? []
  return { ...node, fails: node.independent, mets: node.met,
    items: sources.value ? items.filter(item => sources.value!.some(s =>
      s.session_id === item.session_id && s.question_id === item.question_id)) : items }
})

function itemKey(item: KeyStepRepeatItem): string {
  return `${item.session_id}|${item.question_id}|${item.step_id}`
}

function selectRoot(key: string) {
  root.value = key
  chooseCause(key)
}
function applyTargetKey(): void {
  if (!data.value) return
  const entries = [...repeated.value, ...singleRows.value]
  const entry = entries.find(row => row.key === keyStep.value) ?? entries[0]
  if (!entry) return
  selectRoot(entry.key)
  singlesOpen.value = entry.fails === 1
  void nextTick(() => directory.value?.querySelector('button[aria-pressed="true"]')
    ?.scrollIntoView({ block: 'nearest', inline: 'nearest' }))
}

async function load(): Promise<void> {
  controller?.abort()
  acrossExams.value = false
  data.value = null
  selectRoot('')
  singlesOpen.value = false
  preview.value = null
  questionId.value = null
  if (!studentId.value || !volumeId.value) {
    loadState.value = 'idle'
    return
  }
  controller = new AbortController()
  const active = controller
  loadState.value = 'loading'
  try {
    const response = await fetchStudentKeyStepRepeats(
      studentId.value,
      volumeId.value,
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

watch([studentId, volumeId], load, { immediate: true })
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
    :title="student ? `${student.name} · 卡点溯源` : '卡点溯源'"
    class="student-stuck-chain-dialog"
    @update:open="(value: boolean) => { if (!value) target = null }"
  >
    <template #header-extra>
      <span v-if="student" class="student-stuck-chain__who">{{ formatClassName(student.class_name) }} · 学号 {{ student.student_code }}</span>
      <AppButton v-if="student && volumeId" size="small" :aria-pressed="acrossExams"
        @click="acrossExams = !acrossExams">{{ acrossExams ? '返回步骤链路' : '跨场归并' }}</AppButton>
    </template>
    <StatePanel
      v-if="!volumeId"
      kind="empty"
      title="请先在左侧选择教学学期"
    />
    <StatePanel
      v-else-if="loadState === 'loading'"
      kind="loading"
      title="正在读取卡点溯源…"
    />
    <StatePanel
      v-else-if="loadState === 'error'"
      kind="error"
      title="卡点溯源暂时无法读取。请检查服务后重试。"
      retry-label="重新加载"
      @retry="load"
    />
    <RecurringCauses v-else-if="acrossExams" :student-id="studentId" :volume-id="volumeId" />
    <StatePanel v-else-if="!selected" kind="empty" title="暂无已关联的失分步骤，可在跨场归并中核对历次作答。" />
    <section v-else class="student-stuck-chain" data-testid="student-stuck-chain-dialog">
      <div class="student-stuck-chain__navigation">
        <header class="student-stuck-chain__head">
          <h3>反复卡点 · {{ repeated.length }} 项</h3>
          <p>同一关键步骤在至少 2 道小问独立失分</p>
        </header>
        <div ref="directory" class="student-stuck-chain__scroll">
          <ul @keydown="moveInList($event, '.student-stuck-chain__single')">
            <li v-for="entry in repeated" :key="entry.key">
              <button type="button" class="student-stuck-chain__single app-choice-mark" :aria-pressed="root === entry.key"
                @click="selectRoot(entry.key)">
                {{ entry.name }}
                <small>失分 {{ entry.fails }} 次 · 做到 {{ entry.mets }} 次</small>
              </button>
            </li>
          </ul>
          <div v-if="singleRows.length" class="student-stuck-chain__singles">
            <button type="button" class="student-stuck-chain__toggle app-disclosure app-disclosure--caret"
              :aria-expanded="singlesOpen" :aria-controls="singlesId" @click="singlesOpen = !singlesOpen">
              偶发 · 单次失分 <span>{{ singleRows.length }} 项</span>
            </button>
            <ul v-show="singlesOpen" :id="singlesId" @keydown="moveInList($event, '.student-stuck-chain__single')">
              <li v-for="entry in singleRows" :key="entry.key">
                <button type="button" class="student-stuck-chain__single app-choice-mark" :aria-pressed="root === entry.key"
                  @click="selectRoot(entry.key)">{{ entry.name }}</button>
              </li>
            </ul>
          </div>
        </div>
      </div>
      <StepTraceGraph v-if="trace?.paths[root]" :trace="trace" :root="root" :selected="picked" personal
        @select="chooseCause" @compare="key => chooseCause(key)" />
      <section class="student-stuck-chain__detail" aria-label="作答证据">
        <header class="student-stuck-chain__head" aria-live="polite" data-testid="key-step-chain-detail">
          <p v-if="selected.fails || selected.mets">{{ selected.fails ? '失分作答' : '已完成 · 作答证据' }}</p>
          <h3>{{ selected.name }}</h3>
          <p v-if="selected.fails + selected.mets" class="student-stuck-chain__counts">
            <span v-if="selected.fails">失分 <b>{{ selected.fails }}</b> 次　</span>
            <span v-if="selected.mets">做到 <b>{{ selected.mets }}</b> 次　</span>
            <span v-if="selected.fails">失分率 <b>{{ rate({ independent: selected.fails, observed: selected.fails + selected.mets }) }}%</b></span>
          </p>
          <p v-if="selected.carried || selected.blank || trace?.nodes[picked]?.uncertain">
            <span v-if="selected.carried">受前一步影响 {{ selected.carried }} 次　</span>
            <span v-if="selected.blank">整题未作答 {{ selected.blank }} 次　</span>
            <span v-if="trace?.nodes[picked]?.uncertain">判断不确定 {{ trace.nodes[picked]?.uncertain }} 次</span>
          </p>
        </header>
        <div ref="evidenceList" v-content-change="selected.key" class="student-stuck-chain__scroll">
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
      <AppButton :disabled="!student || !volumeId" @click="openWrongBook">去出错题本</AppButton>
    </template>
  </AppDialog>
  <EvidencePreviewDialog :preview="preview" @close="preview = null" />
  <BankQuestionSheet :question-id="questionId" @close="questionId = null" />
</template>

<style scoped src="./student-stuck-chain-dialog.css"></style>

<style>
.app-dialog.student-stuck-chain-dialog:has(.student-stuck-chain, .recurring) {
  width: min(1420px, calc(100vw - 2 * var(--space-5)));
  height: min(780px, calc(100dvh - 2 * var(--space-7)));
}
.student-stuck-chain-dialog:has(.student-stuck-chain, .recurring) > .app-dialog__body { overflow: hidden; padding: 0; }
.student-stuck-chain__who { color: var(--color-text-secondary); font-size: var(--font-size-dense); }

@media (max-width: 820px) {
  .student-stuck-chain-dialog:has(.student-stuck-chain) > .app-dialog__body { overflow: auto; }
}
</style>
