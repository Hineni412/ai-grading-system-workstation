<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useElementSize } from '@vueuse/core'
import {
  ArrowLeft, ChevronDown, ChevronUp, CircleCheck, CircleX, Clock3, Cpu, Image as ImageIcon,
  Info, Maximize2, Minimize2, RefreshCw, Search, TextQuote, Timer,
} from '@lucide/vue'
import {
  aiDiagnosticsApi, type AiDiagnosticDetail, type AiDiagnosticOutcome, type AiDiagnosticSummary,
} from '../../api/ai-diagnostics'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import AiDiagnosticReader from './AiDiagnosticReader.vue'
import { formatDuration } from './diagnostic-content'
import '../../styles/ai-diagnostics.css'

const kindLabels = new Map(Object.entries({
  recognition: '识别',
  grading: '批改与训练判定',
  tagging: '题库资料与评分标准',
  config_generation: '报告与补答案',
  question_generation: '数学命题与独立验题',
  assembly: 'AI 组卷（旧记录）',
  workspace: '班主任工作台（旧记录）',
}))

const outcomes = [
  { value: '', label: '全部' }, { value: 'success', label: '成功' },
  { value: 'failure', label: '失败' }, { value: 'pending', label: '等待中' },
] as const
const outcomeMeta = {
  success: { tone: 'success', label: '成功' },
  failure: { tone: 'danger', label: '失败' },
  pending: { tone: 'warning', label: '等待中' },
} as const

const icons = { success: CircleCheck, pending: Clock3, failure: CircleX }
type Outcome = '' | AiDiagnosticOutcome
const position = defineModel<{ kind: string; outcome: Outcome; top: number; query: string; selectedId: string }>('position')
const kind = ref(position.value?.kind || 'all')
const outcome = ref<Outcome>(position.value?.outcome ?? '')
const query = ref(position.value?.query ?? '')
const filtered = computed(() => Boolean(kind.value !== 'all' || outcome.value || query.value.trim()))
const previousFilters = ref<{ kind: string; outcome: Outcome; query: string }>()
const items = shallowRef<AiDiagnosticSummary[]>([])
const selectedId = ref(position.value?.selectedId ?? '')
const selected = shallowRef<AiDiagnosticDetail | null>(null)
const listError = ref('')
const detailError = ref('')
const loading = ref(true)
const scopeOpen = ref(false)
const paramsOpen = ref(false)
const focused = ref(false)
const opened = ref(false)
const panel = ref<HTMLElement>()
const sidebar = ref<HTMLElement>()
const { width } = useElementSize(panel)
const narrow = computed(() => width.value > 0 && width.value < 820)
const reading = computed(() => focused.value || (narrow.value && opened.value))
const refreshButton = ref<InstanceType<typeof AppIconButton>>()
let listController: AbortController | undefined
let detailController: AbortController | undefined

function dayKey(iso: string): string {
  const date = new Date(iso)
  return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`
}
function dayLabel(key: string): string {
  const [year, month, day] = key.split('-').map(Number)
  const sameDay = (date: Date) => (
    date.getFullYear() === year && date.getMonth() + 1 === month && date.getDate() === day
  )
  const now = new Date()
  if (sameDay(now)) return '今天'
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (sameDay(yesterday)) return '昨天'
  return `${year === now.getFullYear() ? '' : year + '年'}${month}月${day}日`
}
function timeOfDay(iso: string): string {
  const date = new Date(iso)
  return [date.getHours(), date.getMinutes(), date.getSeconds()]
    .map(n => String(n).padStart(2, '0')).join(':')
}
function kindLabel(value: string): string {
  return kindLabels.get(value) ?? value
}
const dateTimeFormatter = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hour12: false,
})
function formatDiagnosticTime(value: string): string {
  if (!value) return '时间未知'
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? value : dateTimeFormatter.format(parsed)
}

const kinds = computed(() => {
  const values = new Set(['recognition', 'grading', 'tagging', 'config_generation', 'question_generation', ...items.value.map(r => r.request_kind)])
  return [{ value: 'all', label: '全部用途' }, ...Array.from(values, value => ({ value, label: kindLabel(value) }))]
})
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return items.value.filter(item => {
    if (kind.value !== 'all' && kind.value !== item.request_kind) return false
    if (!term) return true
    const stamp = item.started_at_utc
    return [kindLabel(item.request_kind), item.model, dayLabel(dayKey(stamp)), formatDiagnosticTime(stamp), dayKey(stamp)]
      .join(' ').toLowerCase().includes(term)
  })
})
const counts = computed(() => {
  const result = { '': matches.value.length, success: 0, failure: 0, pending: 0 }
  for (const row of matches.value) result[row.outcome]++
  return result
})
const visible = computed(() => matches.value.filter(item => !outcome.value || outcome.value === item.outcome))
const maxTime = computed(() => Math.max(1, ...visible.value.map(item => item.elapsed_ms)))
const currentIndex = computed(() => visible.value.findIndex(r => r.call_id === selectedId.value))
const current = computed(() => visible.value[currentIndex.value])
interface DayGroup { key: string; label: string; entries: AiDiagnosticSummary[] }
const dayGroups = computed<DayGroup[]>(() => {
  const map = new Map<string, DayGroup>()
  for (const item of visible.value) {
    const key = dayKey(item.started_at_utc)
    let group = map.get(key)
    if (!group) {
      group = { key, label: dayLabel(key), entries: [] }
      map.set(key, group)
    }
    group.entries.push(item)
  }
  return [...map.values()]
})

const detailMetaCells = computed(() => {
  const detail = selected.value
  if (!detail) return []
  return [
    { label: '服务地址', value: detail.endpoint_host },
    { label: '接口', value: detail.protocol },
    { label: '思考强度', value: detail.error?.category === 'not_sent'
      ? '未发出'
      : detail.reasoning_effort === null ? '未记录' : detail.reasoning_effort || '服务默认' },
    { label: '尝试', value: `${detail.retry_index + 1} / ${detail.retry_limit + 1}` },
    { label: '图片', value: `${detail.image_count} 张` },
  ]
})

function restoreFilters() {
  const filters = previousFilters.value
  if (!filters) return
  kind.value = filters.kind
  outcome.value = filters.outcome
  query.value = filters.query
}
function clearFilters() {
  previousFilters.value = { kind: kind.value, outcome: outcome.value, query: query.value }
  kind.value = 'all'
  outcome.value = ''
  query.value = ''
}
function reveal(focus = false) {
  const row = sidebar.value?.querySelector<HTMLElement>('[aria-current="true"]')
  if (focus) row?.focus({ preventScroll: true })
  row?.scrollIntoView({ block: 'nearest' })
}
function back() {
  focused.value = false
  opened.value = false
  void nextTick(() => reveal(true))
}
async function step(delta: number, focus = false) {
  const item = visible.value[currentIndex.value + delta]
  if (!item) return
  selectedId.value = item.call_id
  await nextTick()
  reveal(focus)
}
function navigate(event: KeyboardEvent, list = false) {
  if (event.defaultPrevented || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return
  const delta: Record<string, number> = {
    ArrowUp: -1, ArrowDown: 1, Home: -currentIndex.value, End: visible.value.length - 1 - currentIndex.value,
  }
  if (!list && !['ArrowUp', 'ArrowDown'].includes(event.key)) return
  const amount = delta[event.key]
  if (amount == null) return
  event.preventDefault()
  void step(amount, list)
}
function choose(id: string) {
  selectedId.value = id
  if (narrow.value) {
    opened.value = true
    void nextTick(() => panel.value?.querySelector<HTMLElement>('.call-inspector')?.focus())
  }
}
async function loadList() {
  listController?.abort()
  const controller = listController = new AbortController()
  loading.value = true
  listError.value = ''
  try {
    const list = await aiDiagnosticsApi.list({ limit: 100, signal: controller.signal })
    if (!controller.signal.aborted) items.value = list.items
  } catch (error) {
    if (!controller.signal.aborted) listError.value = error instanceof Error ? error.message : '调用记录读取失败'
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}
async function refreshList() {
  await loadList()
  await nextTick()
  if (document.activeElement === document.body) refreshButton.value?.focus()
}
async function loadDetail() {
  detailController?.abort()
  selected.value = null
  detailError.value = ''
  if (!current.value) return
  const controller = detailController = new AbortController()
  try {
    const detail = await aiDiagnosticsApi.detail(current.value.call_id, controller.signal)
    if (!controller.signal.aborted) selected.value = detail
  } catch (error) {
    if (!controller.signal.aborted) detailError.value = error instanceof Error ? error.message : '调用详情读取失败'
  }
}

watch(visible, rows => {
  if (!rows.some(r => r.call_id === selectedId.value)) selectedId.value = rows[0]?.call_id ?? ''
  if (!rows.length) {
    opened.value = false
    focused.value = false
  }
})
watch([kind, outcome, query], () => {
  if (filtered.value) previousFilters.value = undefined
  if (sidebar.value) sidebar.value.scrollTop = 0
  selectedId.value = visible.value[0]?.call_id ?? ''
})
watch(current, (item, old) => {
  if (old && item && selected.value && item.call_id === old.call_id
    && item.outcome === old.outcome && item.outcome !== 'pending') return
  void loadDetail()
})
onMounted(async () => {
  await loadList()
  await nextTick()
  if (sidebar.value && position.value) sidebar.value.scrollTop = position.value.top
})
onBeforeUnmount(() => {
  position.value = { kind: kind.value, outcome: outcome.value, query: query.value, selectedId: selectedId.value, top: sidebar.value?.scrollTop ?? 0 }
  listController?.abort()
  detailController?.abort()
})
</script>

<template>
  <section ref="panel" class="settings-panel ai-diagnostics" aria-label="AI 调用记录"
    :class="{ 'is-reading': reading, 'is-narrow': narrow }" @keydown.esc="reading && back()">
    <header v-show="!reading" class="call-toolbar">
      <div class="call-outcomes" role="group" aria-label="按结果筛选">
        <button v-for="o in outcomes" :key="o.value" type="button" :aria-pressed="outcome === o.value" @click="outcome = o.value">
          <i v-if="o.value" class="call-dot" :class="'is-' + o.value" />
          {{ o.label }}<span class="call-count">{{ counts[o.value] }}</span>
        </button>
      </div>
      <div class="call-query">
        <label class="call-search app-input-group"><Search :size="16" />
          <input v-model="query" type="search" placeholder="搜索用途、模型或时间" aria-label="搜索用途、模型或时间">
        </label>
        <AppSelect v-model="kind" class="call-kind" :options="kinds" :popup-props="{ overlayInnerStyle: { minWidth: '190px' } }" aria-label="用途筛选" />
        <AppIconButton ref="refreshButton" label="刷新调用记录" :icon="RefreshCw" :disabled="loading" variant="secondary" @click="refreshList" />
        <AppIconButton label="记录范围" :icon="Info" @click="scopeOpen = true" />
      </div>
    </header>
    <StatePanel v-if="listError" kind="error" compact title="调用记录暂时无法读取" :description="listError" retry-label="重新加载" @retry="refreshList" />
    <StatePanel v-else-if="loading && !items.length" kind="loading" title="正在读取本机调用记录…" />
    <div v-else-if="!visible.length" class="call-empty">
      <StatePanel kind="empty" :title="filtered ? '没有符合条件的调用记录' : '本机还没有调用记录'"
        :description="filtered ? '本次查看的是最近 ' + items.length + ' 次调用，试试其他用途或状态。' : undefined" />
      <AppButton v-if="filtered" @click="clearFilters">清除筛选</AppButton>
    </div>
    <div v-else class="call-workspace">
      <div v-show="!reading" ref="sidebar" class="call-list" role="group" aria-label="调用列表" @keydown="navigate($event, true)">
        <template v-for="group in dayGroups" :key="group.key">
          <div class="call-day">
            <strong>{{ group.label }}</strong><span>{{ group.entries.length }} 次</span>
            <AppButton v-if="filtered" size="small" variant="ghost" @keydown.stop @click="clearFilters">清除筛选</AppButton>
            <AppButton v-else-if="previousFilters" size="small" variant="ghost" @keydown.stop @click="restoreFilters">恢复筛选</AppButton>
            <span v-else>耗时</span>
          </div>
          <button v-for="item in group.entries" :key="item.call_id" type="button" class="call-row app-choice-mark"
            :title="item.model + ' · 返回 ' + item.response_chars + ' 字符'" :aria-current="selectedId === item.call_id"
            :tabindex="selectedId === item.call_id ? 0 : -1" @click="choose(item.call_id)">
            <span class="call-row-main">
              <strong>{{ kindLabel(item.request_kind) }}<small v-if="item.attempt > 1">第 {{ item.attempt }} 次</small></strong>
              <span class="call-row-facts">
                <time>{{ timeOfDay(item.started_at_utc) }}</time>
                <span><ImageIcon />{{ item.image_count }} 张</span>
                <span :class="'is-' + item.outcome"><component :is="icons[item.outcome]" />{{ outcomeMeta[item.outcome].label }}</span>
              </span>
            </span>
            <span class="call-time">
              {{ item.elapsed_ms || item.outcome !== 'pending' ? formatDuration(item.elapsed_ms) : '—' }}
              <span><i :style="{ width: item.elapsed_ms / maxTime * 100 + '%' }" /></span>
            </span>
          </button>
        </template>
      </div>
      <section v-if="current" v-show="!narrow || reading" class="call-inspector" tabindex="-1" aria-label="选中记录" @keydown="navigate($event)">
        <div class="call-subject">
          <div class="call-title">
            <AppIconButton v-if="narrow" label="返回记录" :icon="ArrowLeft" size="small" @click="back" />
            <h2>{{ kindLabel(current.request_kind) }}</h2>
            <StatusBadge v-bind="outcomeMeta[current.outcome]" />
            <div class="call-actions">
              <AppButton variant="ghost" size="small" :aria-expanded="paramsOpen" @click="paramsOpen = !paramsOpen">
                调用参数<component :is="paramsOpen ? ChevronUp : ChevronDown" :size="14" />
              </AppButton>
              <AppIconButton label="上一条" size="small" :icon="ChevronUp" :disabled="currentIndex <= 0" @click="step(-1)" />
              <AppIconButton label="下一条" size="small" :icon="ChevronDown" :disabled="currentIndex >= visible.length - 1" @click="step(1)" />
              <AppIconButton v-if="!narrow" :label="focused ? '退出专注' : '专注阅读'" size="small"
                :icon="focused ? Minimize2 : Maximize2" @click="focused = !focused" />
            </div>
          </div>
          <div class="call-facts">
            <span><Cpu />{{ current.model || '模型未记录' }}</span>
            <span><Clock3 />{{ formatDiagnosticTime(current.started_at_utc) }}</span>
            <span><Timer />{{ current.elapsed_ms || current.outcome !== 'pending' ? formatDuration(current.elapsed_ms) : '—' }}</span>
            <span><TextQuote />返回 {{ current.response_chars.toLocaleString() }} 字符</span>
          </div>
          <div v-if="paramsOpen && selected" class="call-facts call-params">
            <span v-for="cell in detailMetaCells" :key="cell.label">{{ cell.label }}　{{ cell.value || '未记录' }}</span>
          </div>
        </div>
        <StatePanel v-if="detailError" kind="error" title="这次调用的详情没有加载成功" :description="detailError" retry-label="重新加载" @retry="loadDetail" />
        <AiDiagnosticReader v-else-if="selected" :key="selected.call_id" :detail="selected" />
        <StatePanel v-else kind="loading" title="正在读取这次调用的完整记录…" />
      </section>
    </div>
    <AppDialog v-model:open="scopeOpen" title="记录范围">
      <div class="call-scope">
        <p><strong>“成功”只表示请求完成。</strong>发送正文只留在本机调用日志里，不会写入任务摘要。</p>
        <p><strong>本机唯一正文日志。</strong>文本请求、文本响应与解析／校验原因只写入 <code>logs/llm_diagnostics.jsonl</code>，不会复制到终端、访问日志、任务摘要或浏览器存储，也不会进入 Git 或普通备份。API 密钥、Authorization、Cookie、密码、访问／刷新令牌，以及附件、图片、音频、长 base64 和本机绝对路径不会保留正文。每条最多 1 MB。这里只列出最近 100 次调用，更早的记录仍保存在 logs/llm_diagnostics.jsonl 及其滚动文件里。</p>
      </div>
    </AppDialog>
  </section>
</template>
