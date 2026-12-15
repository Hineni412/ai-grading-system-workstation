<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import {
  BookOpen, Braces, Check, ChevronDown, CircleCheck, Clock3, Copy, Database, FileImage,
  FileInput, FileText, Images, Lightbulb, ListChecks, ScanText, TriangleAlert,
} from '@lucide/vue'
import type { AiDiagnosticDetail } from '../../api/ai-diagnostics'
import { isRecord } from '../../api/validation'
import { formatBytes } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import {
  asList, fieldLabel, formatDuration, parseText, pretty, questionLabels, readMessages, readReport,
} from './diagnostic-content'

const props = defineProps<{ detail: AiDiagnosticDetail }>()
const tabs = [
  { key: 'parsed', label: '解析结果' }, { key: 'request', label: '发送内容' },
  { key: 'response', label: '返回内容' }, { key: 'attachments', label: '附件' },
  { key: 'error', label: '错误与重试' },
] as const
type Tab = (typeof tabs)[number]['key']
const tab = ref<Tab>(props.detail.outcome === 'failure' ? 'error'
  : props.detail.parsed_result != null ? 'parsed' : 'request')
const pane = ref<HTMLElement>()
const positions = new Map<Tab, number>()
const expanded = ref<Partial<Record<Tab, boolean>>>({})
const raw = ref(false)
const previewLimit = 4000
const copied = ref<'ok' | 'failed' | ''>('')
let copyTimer: ReturnType<typeof setTimeout> | undefined
let generation = 0
const source = computed(() => {
  if (tab.value === 'request') return pretty(props.detail.request)
  if (tab.value === 'response') return props.detail.raw_response
  if (tab.value === 'parsed') return pretty(props.detail.parsed_result)
  return ''
})
const data = computed(() => tab.value === 'response' ? parseText(source.value)
  : tab.value === 'parsed' ? props.detail.parsed_result : null)
const report = computed(() => tab.value === 'parsed' ? readReport(data.value) : null)
const messages = computed(() => readMessages(props.detail.request))
const labels = computed(() => questionLabels(messages.value))
const images = computed(() => asList(messages.value.find(m => m.fields?.image_map)?.fields?.image_map))
const issues = computed(() => [props.detail.parse_error, ...props.detail.validation_issue_codes].filter(Boolean).join(' · '))

function imageLabel(index: number) {
  const item = images.value[index]
  return isRecord(item) ? pretty(item.label) : ''
}
function question(id: unknown) {
  const key = pretty(id)
  return labels.value.get(key) || (/^\d+$/.test(key) ? '第 ' + key + ' 题' : key || '未标号')
}

async function switchTab(next: Tab) {
  if (tab.value === next) return
  positions.set(tab.value, raw.value ? 0 : pane.value?.scrollTop ?? 0)
  generation++
  copied.value = ''
  tab.value = next
  raw.value = false
  await nextTick()
  if (pane.value) pane.value.scrollTop = positions.get(next) ?? 0
}
function moveTab(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const current = tabs.findIndex(item => item.key === tab.value)
  const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
    : (current + (event.key === 'ArrowLeft' ? -1 : 1) + tabs.length) % tabs.length
  const button = (event.currentTarget as HTMLElement).querySelectorAll('button')[index]
  button?.focus()
  button?.click()
}
function setRaw(value: boolean) {
  if (value === raw.value) return
  raw.value = value
  if (pane.value) pane.value.scrollTop = 0
}
async function copy() {
  const current = ++generation
  clearTimeout(copyTimer)
  try {
    await navigator.clipboard.writeText(source.value)
    if (current !== generation) return
    copied.value = 'ok'
    copyTimer = setTimeout(() => { copied.value = '' }, 2000)
  } catch {
    if (current !== generation) return
    copied.value = 'failed'
    setRaw(true)
    expanded.value[tab.value] = true
  }
}
onBeforeUnmount(() => {
  generation++
  clearTimeout(copyTimer)
})

// 只处理阅读视图里的纯文本节点，公式错误保留原文，避免把调用正文写到控制台。
const vFormula = {
  async mounted(el: HTMLElement) {
    if (!/[$]|\\[([]/.test(el.textContent ?? '')) return
    try {
      const [{ default: renderMath }] = await Promise.all([
        import('katex/contrib/auto-render'), import('katex/dist/katex.min.css'),
      ])
      if (!el.isConnected) return
      renderMath(el, {
        trust: false, strict: 'ignore', throwOnError: false, maxExpand: 400, maxSize: 10,
        delimiters: [
          { left: '$$', right: '$$', display: true }, { left: '\\[', right: '\\]', display: true },
          { left: '\\(', right: '\\)', display: false }, { left: '$', right: '$', display: false },
        ],
        errorCallback: () => undefined,
      })
    } catch {
      // 字体或解析器加载失败时仍然可以阅读纯文本。
    }
  },
}
</script>

<template>
  <div class="call-tabs" role="tablist" aria-label="调用详情" @keydown="moveTab">
    <button v-for="item in tabs" :id="'call-tab-' + item.key" :key="item.key" type="button" role="tab"
      :aria-selected="tab === item.key" :tabindex="tab === item.key ? 0 : -1" aria-controls="call-paper"
      @click="switchTab(item.key)">
      {{ item.label }}
      <span v-if="item.key === 'attachments'" class="call-count">{{ detail.attachments.length }}</span>
      <i v-if="item.key === 'error' && detail.error" class="call-dot is-failure" />
    </button>
  </div>
  <div id="call-paper" ref="pane" class="call-paper" role="tabpanel" :aria-labelledby="'call-tab-' + tab" tabindex="0">
    <article :key="tab">
      <div v-if="source" class="call-read-tools">
        <h3 v-if="report && !raw"><ScanText />重点问题<span class="call-count">{{ report.problems.length }}</span></h3>
        <h3 v-else-if="tab === 'request' && !raw"><FileInput />任务要求</h3>
        <h3 v-else>
          <component :is="raw ? Braces : FileText" />
          {{ raw ? '原文' : tab === 'response' ? '模型返回' : '解析内容' }}
          <small>{{ source.length.toLocaleString() }} 字符</small>
        </h3>
        <div class="app-segmented" role="group" aria-label="显示方式">
          <button type="button" class="app-segmented__button" :class="{ 'is-active': !raw }" :aria-pressed="!raw" @click="setRaw(false)"><BookOpen />阅读</button>
          <button type="button" class="app-segmented__button" :class="{ 'is-active': raw }" :aria-pressed="raw" @click="setRaw(true)"><Braces />{{ tab === 'response' ? '原文' : 'JSON' }}</button>
        </div>
        <FeedbackBanner v-if="copied === 'failed'" tone="warning" description="无法访问剪贴板，请选中原文后手动复制。" />
        <AppIconButton :label="copied === 'ok' ? '已复制全文' : '复制全文'" :icon="copied === 'ok' ? Check : Copy" size="small" @click="copy" />
      </div>
      <FeedbackBanner v-if="tab === 'parsed' && issues" tone="warning" :description="issues" />
      <template v-if="raw">
        <pre>{{ expanded[tab] ? source : source.slice(0, previewLimit) }}</pre>
        <AppButton v-if="source.length > previewLimit" size="small" @click="expanded[tab] = !expanded[tab]">
          {{ expanded[tab] ? '收起原文' : '展开全文（共 ' + source.length.toLocaleString() + ' 字符）' }}
        </AppButton>
      </template>
      <div v-else-if="report" v-formula>
        <p v-if="!report.problems.length" class="settings-note">未列出重点问题</p>
        <details v-for="(p, i) in report.problems" :key="i" class="call-problem">
          <summary>
            <span class="call-number">{{ i + 1 }}</span>
            <span>
              <strong>{{ pretty(p.title) }}</strong>
              <span v-for="(q, j) in asList(p.question_ids)" :key="j" class="call-ref">{{ question(q) }}</span>
              <span class="call-summary">{{ pretty(p.parent_summary || p.detail) }}</span>
            </span>
            <ChevronDown />
          </summary>
          <div class="call-evidence"><b>作答依据</b><p>{{ pretty(p.detail) || '没有补充说明' }}</p></div>
        </details>
        <h3><ListChecks />逐题反馈<span class="call-count">{{ report.analyses.length }}</span></h3>
        <div class="call-feedback">
          <div v-for="(q, i) in report.analyses" :key="i"><strong>{{ question(q.question_id) }}</strong><span>{{ pretty(q.feedback) }}</span></div>
        </div>
        <h3 v-if="report.strengths.length"><CircleCheck />答题亮点</h3>
        <p v-for="(s, i) in report.strengths" :key="i" class="call-tip">{{ pretty(s) }}</p>
        <h3 v-if="report.suggestions.length"><Lightbulb />改进建议</h3>
        <div v-for="(s, i) in report.suggestions" :key="i" class="call-tip">
          <strong>{{ pretty(s.title) }}　{{ pretty(s.timeframe) }}</strong>
          <p>{{ pretty(s.first_action) }}</p><p>{{ pretty(s.detail) }}</p>
          <p v-if="s.completion_check">完成标准　{{ pretty(s.completion_check) }}</p>
          <p v-if="s.parent_help">家长配合　{{ pretty(s.parent_help) }}</p>
        </div>
      </div>
      <div v-else-if="tab === 'request' && messages.length" v-formula class="call-prompt">
        <div v-for="(message, i) in messages" :key="i">
          <small v-if="messages.length > 1">{{ message.role }}</small>
          <p v-for="(p, j) in message.paragraphs" :key="j">{{ p }}</p>
          <details v-if="message.how"><summary>输出格式<ChevronDown /></summary><pre>{{ message.how }}</pre></details>
          <h3 v-if="message.fields || message.rest"><Database />输入资料</h3>
          <details v-for="(value, key) in message.fields" :key="key">
            <summary>{{ fieldLabel(key) }}<small v-if="Array.isArray(value)">{{ value.length }} 项</small><ChevronDown /></summary>
            <pre>{{ pretty(value) }}</pre>
          </details>
          <pre v-if="message.rest">{{ message.rest }}</pre>
        </div>
      </div>
      <template v-else-if="tab === 'attachments'">
        <h3><Images />图片附件<span class="call-count">{{ detail.attachments.length }}</span></h3>
        <p class="settings-note">{{ detail.attachments.length ? '记录里只保留附件信息，不保存原图。' : '这次请求没有图片附件。' }}</p>
        <details v-for="(a, i) in detail.attachments" :key="a.id">
          <summary><FileImage /><strong>{{ a.id }}</strong>{{ imageLabel(i) || a.purpose }}<small>{{ a.mime_type }} · {{ formatBytes(a.bytes) }}</small><ChevronDown /></summary>
          <p>用途　{{ a.purpose }}</p><pre>SHA-256　{{ a.sha256 }}</pre>
        </details>
      </template>
      <template v-else-if="tab === 'error'">
        <h3 :class="{ 'is-failure': detail.error }">
          <component :is="detail.error ? TriangleAlert : detail.outcome === 'pending' ? Clock3 : CircleCheck" />
          {{ detail.error ? '调用失败' : detail.outcome === 'pending' ? '正在等待返回' : '本次调用没有记录到错误' }}
        </h3>
        <FeedbackBanner v-if="detail.error" tone="error" :description="detail.error.message || '没有安全错误正文。'"
          :title="[detail.error.category, detail.error.exception_type, detail.error.http_status_code ? 'HTTP ' + detail.error.http_status_code : ''].filter(Boolean).join(' · ')" />
        <dl>
          <div><dt>当前尝试</dt><dd>第 {{ detail.retry_index + 1 }} 次，最多 {{ detail.retry_limit + 1 }} 次</dd></div>
          <div><dt>继续重试</dt><dd>{{ detail.will_retry ? '是' : '否' }}</dd></div>
          <div><dt>重试等待</dt><dd>{{ detail.retry_delay_ms ? formatDuration(detail.retry_delay_ms) : '无' }}</dd></div>
        </dl>
      </template>
      <div v-else-if="isRecord(data)" v-formula>
        <section v-for="(value, key) in data" :key="key">
          <h3>{{ fieldLabel(key) }}<span v-if="Array.isArray(value)" class="call-count">{{ value.length }}</span></h3>
          <template v-for="(item, i) in asList(value)" :key="i">
            <details v-if="isRecord(item)" :open="i === 0">
              <summary>{{ pretty(item.title || item.display_label || item.question_id) || '第 ' + (i + 1) + ' 项' }}<ChevronDown /></summary>
              <dl>
                <div v-for="(part, name) in item" :key="name">
                  <dt>{{ fieldLabel(name) }}</dt>
                  <dd><pre v-if="part && typeof part === 'object'">{{ pretty(part) }}</pre><span v-else>{{ pretty(part) }}</span></dd>
                </div>
              </dl>
            </details>
            <p v-else class="call-tip">{{ pretty(item) }}</p>
          </template>
        </section>
      </div>
      <p v-else-if="source" class="call-plain">{{ source }}</p>
      <StatePanel v-else kind="empty" compact :title="detail.outcome === 'pending' ? '等待模型返回' : tab === 'response' ? '没有收到文本返回' : '没有可显示的解析结果'" />
      <p v-if="tab === 'parsed'" class="settings-note">
        解析状态　{{ detail.parse_status }}<span v-if="detail.parse_operations.length">　已在本机修复 {{ detail.parse_operations.join('、') }}</span>
      </p>
    </article>
  </div>
</template>
