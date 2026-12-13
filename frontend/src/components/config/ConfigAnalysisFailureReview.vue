<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import {
  fetchConfigAnalysisFailure,
  type ConfigAnalysisFailure,
  type ConfigAnalysisFailurePoint,
  type ConfigAmbiguousAssetDecision,
  type ConfigSource,
} from '../../api/config-workspace'
import { normalizeAnswerText } from '../../utils/answer-dedupe'
import AppButton from '../design-system/AppButton.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { configAssetPlacement, configQuestionPreviewContent, configSourceAssets, sourceQuestionAssetUrl } from './config-question-materials'

const props = defineProps<{
  source: ConfigSource | null
  assetDecisions?: ConfigAmbiguousAssetDecision[]
  questionIds: string[]
  description: string
  category?: string
  tone: 'error' | 'warning' | 'neutral'
  jobId?: number
  sessionId?: number
  questionDescriptions?: Record<string, string>
}>()

const questionId = ref(props.questionIds[0] ?? '')
const detail = ref<ConfigAnalysisFailure | null>(null)
const loading = ref(false)
const readFailed = ref(false)
const readAttempt = ref(0)
const answerOpen = ref(false)
const comparedPoint = ref<ConfigAnalysisFailurePoint | null>(null)
const answerHeading = ref<HTMLElement | null>(null)
const matchedAnswer = ref<HTMLElement | null>(null)

const question = computed(() => props.source?.questions.find((row) => row.question_id === questionId.value))
const sourceAssets = computed(() => props.source ? configSourceAssets(props.source) : [])
const decisionsByAsset = computed(() => new Map(
  (props.assetDecisions ?? []).map((decision) => [decision.candidate_id, decision]),
))
function previewContent(kind: 'question' | 'answer') {
  if (!question.value) return { blocks: [], supplemental: [] }
  const urls = sourceAssets.value.flatMap((asset) => {
    const decision = decisionsByAsset.value.get(asset.asset_id)
    const placement = configAssetPlacement(asset, decision)
    return decision?.action !== 'ignore' && placement.questionId === questionId.value && placement.assetKind === kind
      ? [asset.asset_url] : []
  })
  return configQuestionPreviewContent(question.value, kind, urls)
}
const questionPreview = computed(() => previewContent('question'))
const answerPreview = computed(() => previewContent('answer'))
const answerBlocks = computed(() => answerPreview.value.blocks)
const questionAsset = computed(() => question.value?.has_question_asset ? assetUrl('question') : '')
const answerAsset = computed(() => question.value?.has_answer_asset ? assetUrl('answer') : '')
const answerAvailable = computed(() => Boolean(
  answerBlocks.value.length || question.value?.answer_preview || answerPreview.value.supplemental.length || answerAsset.value,
))
const issues = computed(() => detail.value?.issues ?? [])
const parts = computed(() => detail.value?.parts ?? [])
const locations = computed(() => issues.value.map((issue) => ({
  issue,
  point: parts.value.find((part) => part.number === issue.part)?.points.find((point) => point.number === issue.point),
})))
const partCountIssue = computed(() => issues.value.some((issue) => issue.path === 'solution_evidence.parts'
  && issue.field === '作答任务数'))
const pointCount = computed(() => parts.value.reduce((count, part) => count + part.points.length, 0))
const flagged = computed(() => new Set(issues.value
  .filter((issue) => issue.point !== null)
  .map((issue) => issue.part + ':' + issue.point)))
const message = computed(() => detail.value?.message || props.questionDescriptions?.[questionId.value] || props.description)

watch(() => props.questionIds, ids => {
  if (!ids.includes(questionId.value)) questionId.value = ids[0] ?? ''
})

function navigateQuestions(event: KeyboardEvent): void {
  if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
  const ids = props.questionIds
  const current = ids.indexOf(questionId.value)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? ids.length - 1
    : event.key === 'ArrowRight' ? (current + 1) % ids.length
      : event.key === 'ArrowLeft' ? (current + ids.length - 1) % ids.length : -1
  if (next < 0 || !ids[next]) return
  event.preventDefault()
  event.stopPropagation()
  questionId.value = ids[next]!
  const buttons = (event.currentTarget as HTMLElement).querySelectorAll('button')
  buttons[next]?.focus()
}

watch([questionId, () => props.sessionId, () => props.jobId, readAttempt], async (_, __, onCleanup) => {
  detail.value = null
  loading.value = false
  answerOpen.value = false
  comparedPoint.value = null
  readFailed.value = false
  if (!props.sessionId || !props.jobId || !questionId.value) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  loading.value = true
  try {
    const response = await fetchConfigAnalysisFailure(props.sessionId, props.jobId, questionId.value, controller.signal)
    if (!controller.signal.aborted) detail.value = response
  } catch {
    if (!controller.signal.aborted) readFailed.value = true
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })

function assetUrl(kind: 'question' | 'answer'): string {
  return props.source ? sourceQuestionAssetUrl(props.source, questionId.value, kind) : ''
}

function questionLabel(id: string): string {
  return /^Q?\d+$/.test(id) ? '第 ' + id.replace(/^Q/, '') + ' 题' : id
}

function answerKey(text: string): string {
  return normalizeAnswerText(text.normalize('NFKC')
    .replace(/\\(?:left|right|displaystyle|therefore)\b|\$/g, '')
    .replace(/\\sqrt\s*\{\s*(\d+)\s*\}/g, '√$1'))
}

function equationResult(text: string): string {
  const equation = /^([A-Z]{1,4})=(?:[^=]+?=)*([+-]?(?:\d+|(?:\d+)?√\d+))$/.exec(answerKey(text))
  return equation ? equation[1] + '=' + equation[2] : ''
}

const answerMatch = computed(() => {
  const point = comparedPoint.value
  if (!point || !point.answer_anchor || point.anchor_truncated) return null
  const anchor = answerKey(point.answer_anchor)
  const blocks = answerBlocks.value
  const exact = blocks.flatMap((block, index) =>
    anchor.length >= 6 && answerKey(block.text).includes(anchor) ? [index] : [])
  if (exact.length === 1) return { index: exact[0]!, byResult: false }
  if (exact.length > 1) return null
  // If intermediate expressions differ, an exact named result can still
  // locate one reference paragraph. It does not compare the derivations.
  const result = equationResult(point.answer_anchor)
  if (!result) return null
  const sameResult = blocks.flatMap((block, index) => {
    const expressions = [...block.text.matchAll(/\${1,2}([^$]+)\${1,2}/g)].map((match) => match[1]!)
    return (expressions.length ? expressions : [block.text]).some((expression) => equationResult(expression) === result)
      ? [index] : []
  })
  return sameResult.length === 1 ? { index: sameResult[0]!, byResult: true } : null
})

async function compareAnswer(point: ConfigAnalysisFailurePoint): Promise<void> {
  comparedPoint.value = point
  answerOpen.value = true
  await nextTick()
  const destination = matchedAnswer.value ?? answerHeading.value
  destination?.focus()
}

function toggleAnswer(): void {
  answerOpen.value = !answerOpen.value
  if (!answerOpen.value) comparedPoint.value = null
}
</script>

<template>
  <div class="failure-review">
    <nav v-if="questionIds.length > 1" class="failure-review__questions" aria-label="本批题目" @keydown="navigateQuestions">
      <AppButton v-for="id in questionIds" :key="id" size="small"
        :tabindex="id === questionId ? 0 : -1"
        :variant="id === questionId ? 'secondary' : 'ghost'" :aria-pressed="id === questionId"
        @click="questionId = id">{{ questionLabel(id) }}</AppButton>
    </nav>
    <div class="failure-review__columns">
      <div class="failure-review__paper">
        <section class="failure-review__section" aria-label="原题">
          <header>
            <h4>{{ questionLabel(questionId) }} · 题干</h4>
            <a v-if="questionAsset" :href="questionAsset" target="_blank" rel="noopener">查看原卷题区</a>
          </header>
          <div class="failure-review__content">
            <QuestionContentRenderer
              :key="questionId" :blocks="questionPreview.blocks" :fallback="question?.question_preview"
              :supplemental-image-urls="questionPreview.supplemental"
              :empty-label="questionAsset ? '' : '当前试卷来源未提供本题题面。'"
              typeset-text
            />
          </div>
        </section>
        <section v-if="answerAvailable" class="failure-review__section" aria-label="参考答案">
          <header ref="answerHeading" tabindex="-1">
            <AppButton variant="disclosure" size="small" :aria-expanded="answerOpen" @click="toggleAnswer">
              {{ answerOpen ? '收起参考答案' : '展开参考答案' }}
            </AppButton>
            <a v-if="answerAsset" :href="answerAsset" target="_blank" rel="noopener">查看原答案题区</a>
          </header>
          <Transition name="fx-disclosure">
            <div v-if="answerOpen" class="failure-review__content failure-review__answer">
              <template v-if="answerMatch">
                <QuestionContentRenderer v-if="answerMatch.index > 0"
                  :blocks="answerBlocks.slice(0, answerMatch.index)" typeset-text />
                <div ref="matchedAnswer" tabindex="-1" class="failure-review__matched">
                  <strong>{{ answerMatch.byResult ? '参考答案中结论相同的段落' : '参考答案中的对应段落' }}</strong>
                  <QuestionContentRenderer :blocks="answerBlocks.slice(answerMatch.index, answerMatch.index + 1)"
                    typeset-text />
                </div>
                <QuestionContentRenderer v-if="answerMatch.index + 1 < answerBlocks.length"
                  :blocks="answerBlocks.slice(answerMatch.index + 1)" :supplemental-image-urls="answerPreview.supplemental"
                  image-alt="原参考答案" />
                <QuestionContentRenderer v-else-if="answerPreview.supplemental.length"
                  :supplemental-image-urls="answerPreview.supplemental" image-alt="原参考答案" />
              </template>
              <template v-else>
                <p v-if="comparedPoint" class="failure-review__muted">未能定位到唯一答案段落，请核对原参考答案。</p>
                <p v-if="comparedPoint?.answer_anchor" class="failure-review__muted">
                  模型给出的答案依据「{{ comparedPoint.answer_anchor }}」
                </p>
                <QuestionContentRenderer :key="questionId" :blocks="answerBlocks" :fallback="question?.answer_preview"
                  :supplemental-image-urls="answerPreview.supplemental"
                  empty-label="" image-alt="原参考答案" typeset-text />
              </template>
            </div>
          </Transition>
        </section>
      </div>
      <div class="failure-review__findings">
        <section class="failure-review__reason app-notice app-notice-detail" :data-tone="tone">
          <strong v-if="category">{{ category }}</strong>
          <p v-if="message">{{ message }}</p>
          <p v-if="loading" class="failure-review__muted" role="status">正在读取已保存的详情…</p>
          <p v-if="readFailed" role="alert" class="failure-review__read-failed">
            暂时无法读取已保存的详情。
            <AppButton variant="ghost" size="small" @click="readAttempt++">重新读取</AppButton>
          </p>
        </section>
        <section v-if="issues.length" class="failure-review__section" aria-label="出错位置">
          <header><h4>出错位置</h4><span class="failure-review__muted">{{ issues.length }} 处</span></header>
          <article v-for="({ issue, point }, index) in locations" :key="issue.path + index" class="failure-review__issue">
            <h5>{{ issue.field }}<small>{{ issue.message }}</small></h5>
            <p v-if="issue.part" class="failure-review__muted">
              模型第 {{ issue.part }} 个作答任务<template v-if="issue.point"> · 第 {{ issue.point }} 个判定点</template>
            </p>
            <div v-if="point" class="failure-review__point-context">
              <strong>{{ point.target || '本判定点' }}</strong>
              <QuestionContentRenderer v-if="point.requirement && point.requirement !== point.target" :fallback="point.requirement"
                empty-label="" />
            </div>
            <dl v-if="issue.expected || issue.actual || issue.references.length" class="failure-review__values">
              <div v-if="issue.expected"><dt>校验要求</dt><dd>{{ issue.expected }}</dd></div>
              <div v-if="issue.references.length">
                <dt>实际引用</dt>
                <dd class="failure-review__references">
                  <span v-for="(reference, refIndex) in issue.references" :key="refIndex"
                    :class="{ 'failure-review__invalid': reference.problem }">
                    {{ reference.label }}<template v-if="reference.problem">（{{ reference.problem }}）</template>
                  </span>
                </dd>
              </div>
              <div v-else-if="issue.actual">
                <dt>实际返回</dt>
                <dd :class="{ 'failure-review__invalid': !issue.actual_is_context }">{{ issue.actual }}</dd>
              </div>
            </dl>
            <div class="failure-review__issue-footer">
              <code v-if="issue.path" :title="issue.path">{{ issue.path }}</code>
              <AppButton v-if="answerAvailable && point" variant="ghost" size="small"
                @click="compareAnswer(point)">对照参考答案</AppButton>
            </div>
          </article>
        </section>
        <details v-if="parts.length" class="failure-review__section failure-review__returned" :open="partCountIssue">
          <summary>已返回的判定点 <span>{{ parts.length }} 个作答任务 · {{ pointCount }} 个判定点</span></summary>
          <section v-for="part in parts" :key="part.number" class="failure-review__part">
            <h5>第 {{ part.number }} 个作答任务<span v-if="part.label"> · {{ part.label }}</span></h5>
            <ol>
              <li v-for="point in part.points" :key="point.number" :value="point.number" :class="{
                'failure-review__flagged': flagged.has(part.number + ':' + point.number),
              }">
                <div>
                  {{ point.target || point.requirement || '已返回' }}
                  <span v-if="flagged.has(part.number + ':' + point.number)"> · 有字段报错</span>
                </div>
                <AppButton v-if="answerAvailable" variant="ghost" size="small"
                  :aria-label="'作答任务 ' + part.number + ' 第 ' + point.number + ' 点对照参考答案'"
                  @click="compareAnswer(point)">对照答案</AppButton>
              </li>
            </ol>
          </section>
        </details>
      </div>
    </div>
  </div>
</template>

<style scoped>
.failure-review {
  display: grid;
  gap: var(--space-3);
  padding: var(--space-3);
  color: var(--color-text-primary);
}
.failure-review__questions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
}
.failure-review__columns {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  align-items: start;
  gap: var(--space-3);
  overflow-wrap: anywhere;
}
.failure-review__paper,
.failure-review__findings,
.failure-review__values {
  display: grid;
  gap: var(--space-3);
  min-width: 0;
}
.failure-review__section {
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  min-width: 0;
}
.failure-review__section > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
}
.failure-review h4, .failure-review h5, .failure-review p { margin: 0; }
.failure-review h4, .failure-review h5 { font-weight: var(--font-weight-semibold); }
.failure-review__section > header a {
  color: var(--color-accent);
  flex-shrink: 0;
  font-size: var(--font-size-caption);
  text-decoration: underline;
  text-underline-offset: 3px;
}
.failure-review__content,
.failure-review__issue,
.failure-review__part {
  padding: var(--space-3);
  border-block-start: var(--border-width) solid var(--color-border-subtle);
}
.failure-review__reason {
  display: grid;
  gap: var(--space-1);
  padding: var(--space-3);
  border-radius: var(--radius-control);
  color: var(--app-notice-ink);
}
.failure-review__issue { display: grid; gap: var(--space-2); }
.failure-review__issue h5,
.failure-review__issue h5 small,
.failure-review__invalid,
.failure-review__read-failed,
.failure-review__flagged > div {
  color: var(--color-danger);
}
.failure-review__issue h5 small {
  display: inline-block;
  margin-inline-start: var(--space-2);
  font-weight: var(--font-weight-normal);
}
.failure-review__point-context {
  display: grid;
  gap: var(--space-1);
  padding-inline-start: var(--space-2);
  border-inline-start: 2px solid var(--color-accent);
}
.failure-review__values {
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 145px), 1fr));
  margin: 0;
}
.failure-review__muted,
.failure-review__values dt,
.failure-review__issue-footer code,
.failure-review__returned summary span {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.failure-review__values dd { margin: 0; }
.failure-review__references { display: grid; gap: var(--space-1); }
.failure-review__invalid { font-weight: var(--font-weight-semibold); }
.failure-review__issue-footer {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--space-1) var(--space-2);
}
.failure-review__issue-footer code { min-width: 0; overflow-wrap: anywhere; }
.failure-review__returned summary {
  cursor: pointer;
  padding: var(--space-2) var(--space-3);
  color: var(--color-accent);
}
.failure-review__returned summary span { margin-inline-start: var(--space-2); }
.failure-review__part ol {
  margin: var(--space-1) 0 0;
  padding-inline-start: var(--space-4);
  list-style: decimal;
}
.failure-review__part li + li { margin-block-start: var(--space-1); }
.failure-review__part li > div { display: inline; }
.failure-review__answer { display: grid; gap: var(--space-2); }
.failure-review__matched {
  padding: var(--space-2);
  border-inline-start: 2px solid var(--color-accent);
  background: var(--color-bg-subtle);
  scroll-margin-block-start: var(--space-4);
}
.failure-review__matched > strong {
  color: var(--color-accent);
  font-size: var(--font-size-caption);
}
</style>
