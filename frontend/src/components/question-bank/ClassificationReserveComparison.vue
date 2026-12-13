<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Option as TOption, OptionGroup as TOptionGroup } from 'tdesign-vue-next'
import { questionBankApi, type QuestionBankDetail, type QuestionSolutionEvidenceResponse } from '../../api/question-bank'
import type { ClassificationField, ClassificationOverview } from '../../api/question-bank-classification'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppSelect from '../design-system/AppSelect.vue'
import { vSelectInput } from '../../lib/utils'
import QuestionContentRenderer from './QuestionContentRenderer.vue'

const props = defineProps<{ overview: ClassificationOverview; disabled: boolean }>()
const emit = defineEmits<{ organize: [field: ClassificationField, label: string] }>()
const inlineReasonLimit = 60
const fields = computed(() => props.overview.fields.filter(field => field.question_count > 0))
const organizeKey = ref<ClassificationField>()
const organizeField = computed(() => fields.value.find(field => field.key === organizeKey.value) ?? fields.value[0])
const collator = new Intl.Collator('zh-CN', { numeric: true })
const questions = computed(() => {
  const ids = new Set(fields.value.flatMap(field => field.question_ids))
  return Array.from(ids, id => {
    const meta = props.overview.question_meta[id]
    return { id, paper: meta?.paper ?? '', number: meta?.number ?? '—' }
  })
    .sort((a, b) => collator.compare(a.paper, b.paper) || collator.compare(a.number, b.number) || a.id - b.id)
})
const papers = computed(() => {
  const groups = new Map<string, typeof questions.value>()
  for (const question of questions.value) {
    const group = groups.get(question.paper)
    if (group) group.push(question)
    else groups.set(question.paper, [question])
  }
  return groups
})
const selected = ref<number>()
const current = computed(() => questions.value.find(question => question.id === selected.value) ?? questions.value[0])
const position = computed(() => questions.value.findIndex(question => question.id === current.value?.id))
function move(offset: number) { selected.value = questions.value[position.value + offset]?.id }

const detail = ref<QuestionBankDetail>()
const evidence = ref<QuestionSolutionEvidenceResponse>()
const stemFailed = ref(false)
const evidenceFailed = ref(false)
const retry = ref(0)
watch([() => current.value?.id, () => props.overview, retry], ([id], _, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  detail.value = undefined
  evidence.value = undefined
  stemFailed.value = false
  evidenceFailed.value = false
  if (!id) return
  const { signal } = controller
  void questionBankApi.getQuestion(id, signal).then(result => {
    if (!signal.aborted) detail.value = result
  }).catch(() => { if (!signal.aborted) stemFailed.value = true })
  void questionBankApi.getSolutionEvidence(id, signal).then(result => {
    if (!signal.aborted) evidence.value = result
  }).catch(() => { if (!signal.aborted) evidenceFailed.value = true })
}, { immediate: true })

const gaps = computed(() => {
  const id = current.value?.id
  if (!id) return []
  const records = fields.value.flatMap(field => field.items.filter(item => item.question_ids.includes(id))
    .map(item => ({ item, label: field.label })))
  const rows: { key: string; location: string; target: string; labels: string[]; reasons: string[] }[] = []
  const located = new Set<string>()
  for (const [i, part] of (evidence.value?.evidence?.parts ?? []).entries()) {
    const label = part.label.trim() || `第（${i + 1}）问`
    const partName = /^\d+$/.test(label) ? `第（${label}）问` : label
    const resultOnly = ['exact_objective', 'short_answer_points'].includes(part.response_mode)
    for (const [j, point] of part.evidence_points.entries()) {
      const pid = point.evidence_point_id
      const matches = records.filter(({ item }) => item.point_ids?.includes(pid)
        && (!item.evidence_version_id || item.evidence_version_id === evidence.value?.evidence_version_id))
      if (!matches.length) continue
      const step = resultOnly ? (part.evidence_points.length > 1 ? `第 ${j + 1} 个答案项` : '作答结果') : `第 ${j + 1} 步`
      rows.push({ key: pid, location: `${partName} · ${step}`, target: point.target,
        labels: matches.map(({ label }) => label),
        reasons: matches.map(({ item, label }) => `${label} · ${item.point_reasons?.[pid] || item.reason}`) })
      for (const { item } of matches) located.add(`${item.key}/${pid}`)
    }
  }
  for (const { item, label } of records) {
    const ids = item.point_ids ?? []
    const missing = ids.filter(pid => !located.has(`${item.key}/${pid}`))
    if (ids.length && !missing.length) continue
    rows.push({ key: item.key, location: ids.length ? '未定位到当前判定点' : '整题',
      target: item.proposed_name || '', labels: [label],
      reasons: missing.length && item.point_reasons ? missing.map(pid => item.point_reasons![pid] || item.reason) : [item.reason] })
  }
  return rows
})
const previewImages = computed(() => detail.value?.rich_content.question_blocks.length ? []
  : (detail.value?.previews ?? []).flatMap(p => p.preview_type === 'question' && p.url ? [p.url] : []))
</script>

<template>
  <section v-if="current" class="reserve-comparison" aria-label="原题对照">
    <header class="reserve-comparison__bar">
      <h3>原题对照</h3>
      <nav aria-label="待归类题目导航">
        <AppButton size="small" variant="secondary" :disabled="position <= 0" @click="move(-1)">上一题</AppButton>
        <AppSelect v-select-input size="small" aria-label="选择原卷题号" :value="current.id" @change="v => { if (typeof v === 'number') selected = v }">
          <TOptionGroup v-for="[paper, items] in papers" :key="paper" :label="paper || '未命名试卷'">
            <TOption v-for="q in items" :key="q.id" :value="q.id" :label="`第 ${q.number} 题`" />
          </TOptionGroup>
        </AppSelect>
        <AppButton size="small" variant="secondary" :disabled="position === questions.length - 1" @click="move(1)">下一题</AppButton>
        <span class="reserve-muted" aria-live="polite">清单 {{ position + 1 }} / {{ questions.length }}</span>
      </nav>
    </header>
    <div :key="current.id" class="reserve-comparison__body">
      <section class="reserve-stem" aria-label="原题预览">
        <h4>第 {{ current.number }} 题</h4>
        <p class="reserve-muted">{{ current.paper }}</p>
        <QuestionContentRenderer v-if="detail" :blocks="detail.rich_content.question_blocks" :fallback="detail.question_text"
          :supplemental-image-urls="previewImages" :image-alt="`第 ${current.number} 题配图`" pair-figure-captions />
        <StatePanel v-else-if="stemFailed" compact kind="error" title="原题读取失败" retry-label="重试" @retry="retry++" />
        <StatePanel v-else compact kind="loading" title="正在读取原题…" />
      </section>
      <section class="reserve-gaps" aria-label="待归类项目">
        <h4>待归类项目</h4>
        <StatePanel v-if="evidenceFailed" compact kind="error" title="判定点读取失败" retry-label="重试" @retry="retry++" />
        <StatePanel v-if="!evidence && !evidenceFailed" compact kind="loading" title="正在定位小问…" />
        <ul v-else>
          <li v-for="row in gaps" :key="row.key">
            <strong>{{ row.location }}</strong>
            <QuestionContentRenderer v-if="row.target" :fallback="row.target" />
            <div class="reserve-gaps__labels"><span v-for="label in row.labels" :key="label">{{ label }}待归类</span></div>
            <p v-if="row.reasons.length === 1 && row.reasons[0]!.length <= inlineReasonLimit" class="reserve-reason">{{ row.reasons[0] }}</p>
            <details v-else class="reserve-reasons">
              <summary>查看完整理由</summary>
              <p v-for="(reason, index) in row.reasons" :key="index">{{ reason }}</p>
            </details>
          </li>
        </ul>
      </section>
    </div>
    <footer v-if="organizeField" class="reserve-comparison__bar">
      <label>批量整理
        <AppSelect v-select-input size="small" aria-label="批量整理字段" :value="organizeField.key"
          :options="fields.map(f => ({ value: f.key, label: `${f.label} · ${f.question_count} 题` }))"
          @change="v => { organizeKey = fields.find(f => f.key === v)?.key }" />
      </label>
      <AppButton size="small" variant="secondary" :disabled="disabled || (organizeField.ready_question_count ?? organizeField.question_count) === 0"
        @click="emit('organize', organizeField.key, organizeField.label)">{{ organizeField.ready_question_count === 0 ? '已分析，等待新证据' : '查看范围并整理' }}</AppButton>
      <small v-if="organizeField.question_count > 60">每批最多 60 题</small>
    </footer>
  </section>
</template>

<style scoped>
.reserve-comparison { min-width: 0; color: var(--color-text-primary); }
.reserve-comparison__bar, nav, label, .reserve-gaps__labels { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.reserve-comparison__bar { justify-content: space-between; gap: 16px; padding: 8px 0 12px; }
h3, h4, .reserve-gaps p { margin: 0; }
h3, h4 { font-size: var(--font-size-h3); }
.reserve-muted, .reserve-reason, .reserve-reasons, footer { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.app-select { width: 155px; max-width: 100%; }
.reserve-comparison__body { display: grid; grid-template-columns: minmax(0, 3fr) minmax(260px, 2fr); align-items: start; border: 1px solid var(--color-border-default); border-radius: var(--radius-panel); background: var(--card); }
.reserve-stem, .reserve-gaps { min-width: 0; padding: 16px 20px; overflow-wrap: anywhere; }
.reserve-stem > p { margin: 2px 0 14px; }
.reserve-gaps { border-left: 1px solid var(--color-border-default); }
.reserve-gaps ul { list-style: none; padding: 0; margin: 0; }
.reserve-gaps li { display: grid; gap: 7px; padding: 12px 0; }
.reserve-gaps li + li { border-top: 1px solid var(--color-border-default); }
.reserve-gaps__labels span { font-size: var(--font-size-caption); color: var(--color-accent); background: var(--color-bg-subtle); border: 1px solid var(--color-border-default); border-radius: var(--radius-control); padding: 1px 7px; }
.reserve-reason, .reserve-reasons { max-inline-size: 42em; line-height: var(--line-height-body); }
.reserve-reasons summary { cursor: pointer; width: fit-content; }
.reserve-reasons p { margin-block-start: var(--space-2); }
footer.reserve-comparison__bar { justify-content: flex-start; padding-top: 12px; }
</style>
