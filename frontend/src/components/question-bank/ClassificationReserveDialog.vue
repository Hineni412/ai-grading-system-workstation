<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import { classificationApi, type ClassificationField, type ClassificationPreparation, type ClassificationResult } from '../../api/question-bank-classification'
import { isAmbiguousWriteError } from '../../api/errors'
import { TERMINAL_JOB_STATUSES, jobApi } from '../../api/jobs'
import { useJobStore } from '../../stores/jobs'

const props = defineProps<{ open: boolean; field: ClassificationField; label: string; reviewJobId: number | null; modelName?: string | null; questionMeta?: Record<string, { number: string; paper: string }> }>()
const emit = defineEmits<{ close: []; refreshed: []; openQuestion: [questionId: number] }>()
const jobs = useJobStore()
const preparation = ref<ClassificationPreparation | null>(null)
const sourceId = ref<number | null>(null)
const publishId = ref<number | null>(null)
const selected = ref<string[]>([])
const activeGroup = ref('')
const busy = ref(false)
const message = ref('')
const ambiguous = ref(false)
const preparedToken = ref('')
const source = computed(() => sourceId.value ? jobs.jobs[sourceId.value] : null)
const publication = computed(() => publishId.value ? jobs.jobs[publishId.value] : null)
const result = computed(() => (source.value?.result ?? {}) as ClassificationResult)
const published = computed(() => (publication.value?.result ?? {}) as ClassificationResult)
const groups = computed(() => result.value.groups ?? [])
const current = computed(() => groups.value.find(g => g.id === activeGroup.value) ?? groups.value[0])
const publishable = computed(() => groups.value.filter(g => g.action !== 'keep'))
const running = computed(() => [source.value, publication.value].find(j => j && !TERMINAL_JOB_STATUSES.has(j.status)))
const ready = computed(() => ['ready_for_review', 'dismissed'].includes(result.value.outcome ?? '') && !publication.value)
const done = computed(() => published.value.outcome === 'published' || result.value.outcome === 'published')
const storageKey = computed(() => 'qb-classification-pending:'+props.field)
let sequence = 0
async function load() {
  const seq = ++sequence
  busy.value = true; message.value = ''; preparation.value = null; sourceId.value = null; publishId.value = null
  selected.value = []; activeGroup.value = ''; ambiguous.value = false
  try {
    if (props.reviewJobId) {
      const value = await jobApi.getJob(props.reviewJobId)
      if (seq === sequence && props.open) { sourceId.value = value.id; jobs.track(value, { announce: false }) }
      return
    }
    const saved = localStorage.getItem(storageKey.value)
    if (saved) {
      const pending = JSON.parse(saved) as { preparation: ClassificationPreparation; token: string }
      if (/^[0-9a-f]{32}$/.test(pending.token) && pending.preparation.field === props.field) {
        preparation.value = pending.preparation; preparedToken.value = pending.token; ambiguous.value = true; return
      }
      localStorage.removeItem(storageKey.value)
    }
    const prepared = await classificationApi.prepare(props.field, [])
    if (seq === sequence && props.open) preparation.value = prepared
  } catch (error) { if (seq === sequence) message.value = error instanceof Error ? error.message : '分类资料暂时无法读取' }
  finally { if (seq === sequence) busy.value = false }
}
watch(() => [props.open, props.reviewJobId] as const, ([open]) => { if (open) void load(); else sequence++ }, { immediate: true })
watch(groups, value => {
  if (!activeGroup.value) activeGroup.value = value[0]?.id ?? ''
  // New formal vocabulary is never preselected on behalf of a teacher.
  selected.value = selected.value.filter(id => value.some(g => g.id === id && g.action !== 'keep'))
})
watch(() => [source.value?.status, publication.value?.status], () => {
  if (source.value && TERMINAL_JOB_STATUSES.has(source.value.status)) emit('refreshed')
  if (publication.value && TERMINAL_JOB_STATUSES.has(publication.value.status)) {
    emit('refreshed')
    if (publication.value.status !== 'succeeded') {
      message.value = publication.value.error || publication.value.detail || '发布未完成，原内容保留。可以重试本地确认。'
      publishId.value = null
    }
  }
})
function toggle(id: string) { selected.value = selected.value.includes(id) ? selected.value.filter(v => v !== id) : [...selected.value, id] }
async function organize() {
  if (!preparation.value || busy.value) return
  if (!ambiguous.value) preparedToken.value = crypto.randomUUID().replace(/-/g, '')
  localStorage.setItem(storageKey.value, JSON.stringify({ preparation: preparation.value, token: preparedToken.value }))
  busy.value = true; message.value = ''
  try {
    const job = await classificationApi.organize(preparation.value, preparedToken.value)
    sourceId.value = job.id; jobs.track(job, { announce: false }); localStorage.removeItem(storageKey.value); ambiguous.value = false
  } catch (error) {
    if (isAmbiguousWriteError(error)) { ambiguous.value = true; message.value = '提交结果尚未确认，请找回原任务。'; return }
    localStorage.removeItem(storageKey.value)
    message.value = error instanceof Error ? error.message : '整理未能提交'
  } finally { busy.value = false }
}
async function dismiss() {
  if (!sourceId.value || busy.value) return
  busy.value = true; message.value = ''
  try { await classificationApi.dismiss(sourceId.value); emit('refreshed'); emit('close') }
  catch (error) { message.value = error instanceof Error ? error.message : '暂时无法保留本批储备' }
  finally { busy.value = false }
}
async function publish() {
  if (!sourceId.value || !selected.value.length || busy.value) return
  busy.value = true; message.value = ''
  try {
    const job = await classificationApi.publish(sourceId.value, selected.value)
    publishId.value = job.id; jobs.track(job, { announce: false })
  } catch (error) { message.value = error instanceof Error ? error.message : '确认结果暂时无法读取，请再次找回本次发布' }
  finally { busy.value = false }
}
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <AppDialog :open="open" :title="ready ? '确认分类建议 · '+label : 'AI 整理 · '+label" width="wide" class="qb-classification-dialog" @update:open="value => { if (!value) emit('close') }">
    <p v-if="message" role="alert" class="qb-workflow-read-error">{{ message }}</p>
    <p v-if="busy && !source && !preparation" role="status">正在读取本批题目与字段…</p>
    <div v-if="running" class="qb-classification-progress" role="status"><h3>{{ running.stage || '正在处理' }}</h3><progress :value="running.progress" max="1" /><p>{{ running.detail }}</p></div>
    <template v-else-if="done">
      <h3>分类已确认</h3><p>已确认 {{ published.confirmed_count ?? 0 }} 组，新增 {{ published.published_count ?? 0 }} 个正式词条，处理 {{ published.assigned_count ?? 0 }} 道题目。</p>
      <p v-for="entry in published.excluded ?? []" :key="entry.id">题目 {{ entry.id }}：{{ entry.reason }}</p>
    </template>
    <div v-else-if="ready && groups.length" class="qb-focus-layout">
      <nav class="qb-focus-nav" aria-label="本次分类建议">
        <p class="qb-focus-nav__caption">{{ publishable.length }} 组可确认 · 请逐组核对</p>
        <button v-for="group in groups" :key="group.id" type="button" :class="{ 'is-active': current?.id === group.id }" :aria-pressed="current?.id === group.id" @click="activeGroup = group.id">
          <span>{{ group.name || '继续储备' }}</span><small>{{ group.action === 'new' ? '新增建议' : group.action === 'existing' ? '归入已有' : group.action === 'not_applicable' ? '无需关键步骤' : '等待新证据' }} · {{ group.question_count }} 题</small>
          <span v-if="selected.includes(group.id)" class="qb-selection-note">已勾选</span>
        </button>
      </nav>
      <section v-if="current" class="qb-focus-detail">
        <h3>{{ current.name || '暂不新增分类' }}</h3><p v-if="current.section_label" class="qb-focus-muted">{{ current.section_label }}</p>
        <p>{{ current.reason }}</p>
        <dl v-if="current.definition" class="qb-classification-definition"><dt>定义</dt><dd>{{ current.definition }}</dd><dt>纳入</dt><dd>{{ current.include_scope }}</dd><dt>排除</dt><dd>{{ current.exclude_scope }}</dd></dl>
        <TCheckbox v-if="current.action !== 'keep'" class="qb-classification-check" :checked="selected.includes(current.id)" @change="toggle(current.id)">确认这一组{{ current.action === 'new' ? '，发布新词条并关联题目' : current.action === 'not_applicable' ? '，无需独立关键步骤，退出待归类' : '，使用已有分类关联题目' }}</TCheckbox>
        <h4>归并依据 · {{ current.question_count }} 道不同题目</h4>
        <ul class="qb-evidence-list"><li v-for="entry in current.evidence" :key="entry.id"><button type="button" class="qb-link" @click="emit('openQuestion', entry.question_id)">{{ questionMeta?.[String(entry.question_id)] ? (questionMeta[String(entry.question_id)]!.paper+' · 第 '+questionMeta[String(entry.question_id)]!.number+' 题') : ('查看题目 '+entry.question_id) }}</button><span>{{ entry.target || '按题面与判定资料归并' }}</span></li></ul>
      </section>
    </div>
    <template v-else-if="preparation && !source">
      <div class="qb-focus-layout qb-classification-preflight"><div class="qb-preflight-number"><b>{{ preparation.question_count }}</b><span>道不同题目</span><small>{{ preparation.item_count }} 项字段证据</small></div><section class="qb-focus-detail"><h3>先选已有词，再归并新词建议</h3><p>本次只整理“{{ preparation.label }}”。至少 3 道不同题目支持的新分类才形成新增建议。已有分类匹配和无需关键步骤的审定，不受这个题数门槛限制。</p><p>AI 的结果先保存为草稿。你勾选确认后，正式词条和题目关联才会生效。</p><p class="qb-focus-muted">使用模型：{{ preparation.model_name || modelName || '题库当前配置的模型' }}。本批最多发送 {{ preparation.planned_requests }} 次请求，按服务商计费。结果未知时不会自动重发。</p></section></div>
    </template>
    <template v-else-if="source && !running && !ready && !done"><p role="alert">{{ source.error || source.detail || '本次整理没有可确认结果。保留原任务，不会自动追加请求。' }}</p></template>
    <template #footer>
      <AppButton variant="secondary" @click="emit('close')">{{ running ? '转到后台' : '关闭' }}</AppButton>
      <AppButton v-if="preparation && !source" variant="primary" :disabled="busy" @click="organize">{{ ambiguous ? '找回本次任务' : '确认整理 · '+preparation.question_count+' 题' }}</AppButton>
      <AppButton v-if="ready" variant="ghost" :disabled="busy" @click="dismiss">本批暂不采用</AppButton>
      <AppButton v-if="ready" variant="primary" :disabled="busy || !selected.length" @click="publish">确认所选 {{ selected.length }} 组</AppButton>
    </template>
  </AppDialog>
</template>
