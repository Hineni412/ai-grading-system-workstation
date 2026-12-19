<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { Ellipsis, Keyboard } from '@lucide/vue'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { Checkbox as TCheckbox, Option as TOption } from 'tdesign-vue-next'
import { computed, nextTick, ref, watch } from 'vue'
import type { PersonalizedPaperInstance, TrainingAssessmentPoint, TrainingAssessmentQuestion, TrainingPaperItemBlocks, TrainingPointState, TrainingScanBatch } from '../../api/training'
import { trainingApi } from '../../api/training'
import { vContentChange, vSelectInput } from '../../lib/utils'
import { issueLabel, needsReview, pointKey, resultTotals, stateLabel, type ReturnRow } from '../../features/training/training-return'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppSelect from '../design-system/AppSelect.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import TrainingFeedbackSheet from './TrainingFeedbackSheet.vue'
import TrainingScanIssueForm from './TrainingScanIssueForm.vue'
const props = defineProps<{ row: ReturnRow; batch: TrainingScanBatch; paper?: PersonalizedPaperInstance; busy: boolean; notes: Record<string, string>; hasNext: boolean }>()
const emit = defineEmits<{
  viewInSheet: [order: number]
  lock: [q: TrainingAssessmentQuestion, p: TrainingAssessmentPoint, state: TrainingPointState]
  note: [key: string, value: string]; onlyPending: [value: boolean]; view: [value: 'points' | 'feedback']
  assess: [kind: 'assess' | 'retry' | 'manual']; recover: []; query: []; publish: []; cancel: []; next: []; replay: []; withdraw: []
  resolve: [action: 'match' | 'replace' | 'dismiss', paperId: string, pageNumber: number]; openDraft: [id: string]
}>()
const body = ref<HTMLElement | null>(null)
const publishButton = ref<InstanceType<typeof AppButton> | null>(null)
const feedbackTab = ref<HTMLButtonElement | null>(null)
const frozenItems = ref<TrainingPaperItemBlocks[]>([])
const frozenLoad = ref<'loading' | 'error' | 'idle'>('idle')
const reloadItems = ref(0)
watch([() => props.paper?.paper_instance_id, reloadItems], async ([id], _, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  frozenItems.value = []
  frozenLoad.value = 'idle'
  if (!id) return
  frozenLoad.value = 'loading'
  try {
    const { items } = await trainingApi.paperInstanceItems(id, controller.signal)
    if (controller.signal.aborted) return
    frozenItems.value = items
    frozenLoad.value = 'idle'
  } catch {
    if (!controller.signal.aborted) frozenLoad.value = 'error'
  }
}, { immediate: true })
const itemBlocks = (q: TrainingAssessmentQuestion) =>
  frozenItems.value.find(item => item.task_item_code === q.task_item_code || item.item_order === q.item_order)
const assessment = computed(() => props.row.record?.assessment)
const feedback = computed(() => props.row.record?.feedback)
const totals = computed(() => resultTotals(assessment.value))
const editingDisabled = computed(() => props.busy || Boolean(props.row.record?.busy) || Boolean(props.row.record?.loading) || props.row.stage === 'running')
const expanded = ref<Record<string, boolean>>({})
const showReview = computed(() => Boolean(assessment.value) && ['review', 'update', 'done'].includes(props.row.stage))
const showFeedback = computed(() => Boolean(feedback.value) && props.row.record?.view === 'feedback')
const onlyPending = computed(() => props.row.stage === 'review' && Boolean(props.row.record?.onlyPending))
const canPublish = computed(() => ['review', 'update'].includes(props.row.stage) && totals.value.completed > 0)
const reviewStatus = computed(() => {
  if (props.row.stage === 'done') return '已更新掌握度'
  if (props.row.stage === 'update') return '待更新掌握度'
  return totals.value.pending ? `待复核 ${totals.value.pending} 点` : '仍有题目待复核'
})
const staleFeedback = computed(() => feedback.value && feedback.value.status !== 'withdrawn' && feedback.value.source_review_revision !== assessment.value?.review_revision)
const questions = computed(() => {
  const items = assessment.value?.questions ?? []
  if (!onlyPending.value) return items
  return items.map(q => ({ ...q, review_points: q.review_points.filter(needsReview) }))
    .filter(q => q.review_points.length || q.review_status !== 'completed')
})
const states: TrainingPointState[] = ['met', 'not_met', 'unreadable']
const manualRun = computed(() => Boolean(assessment.value?.issue_codes?.includes('teacher_manual')))
const requestDetails = computed(() => {
  const result = assessment.value
  if (!result) return ''
  const method = manualRun.value ? '人工判定' : result.model_name || '模型判定'
  return `${method} · ${result.expected_question_count} 题 · ${result.usage.total_tokens.toLocaleString()} tokens`
})
const showRequestActions = computed(() => ['unjudged', 'failed'].includes(props.row.stage))
const recoverable = computed(() => assessment.value?.workflow_status === 'recoverable')
const recoverLabel = computed(() => assessment.value?.error_code === 'response_saved' ? '恢复已保存返回' : '本地恢复判定')
const canRetry = computed(() => !recoverable.value && assessment.value?.questions.every(q => !q.review_points.some(p => p.candidate_state)))
function key(q: TrainingAssessmentQuestion, p: TrainingAssessmentPoint) { return props.row.submission ? pointKey(props.row.submission, q, p) : '' }
function pendingLabel(p: TrainingAssessmentPoint) { return manualRun.value ? '待判定' : p.candidate_state === 'unreadable' ? 'AI 无法辨认' : !p.candidate_state ? 'AI 未判定' : 'AI 拿不准' }
function closeMenu(event: KeyboardEvent) {
  const menu = event.currentTarget as HTMLDetailsElement
  menu.open = false
  menu.querySelector('summary')?.focus()
}
function focusPending() {
  const point = body.value?.querySelector<HTMLElement>('[data-pending="true"]')
  if (!point || !body.value) return
  const box = point.getBoundingClientRect(), scrollbox = body.value.getBoundingClientRect()
  body.value.scrollTop += box.top - scrollbox.top - 8
  point.focus({ preventScroll: true })
}
watch([() => props.row.id, showFeedback], async ([id, visible], previous) => {
  await nextTick()
  if (body.value) body.value.scrollTop = 0
  if (visible && id === previous?.[0]) feedbackTab.value?.focus({ preventScroll: true })
  if (!visible && !document.activeElement?.closest('.return-queue,[role="dialog"]')) focusPending()
}, { immediate: true })
watch([() => props.row.id, () => assessment.value?.review_revision], async ([id, revision], [previousId, previousRevision]) => {
  if (id !== previousId || revision === previousRevision) return
  await nextTick()
  if (props.row.stage === 'update') publishButton.value?.focus()
  else focusPending()
})
defineExpose({ focusPending })
</script>
<template>
  <section class="return-ledger" aria-label="判定点台账">
    <header class="return-ledger__header">
      <div class="ledger-heading">
        <div class="ledger-title">
          <div v-if="showReview" class="ledger-student">
            <h2>{{ row.submission?.student_name || row.submission?.student_code || row.submission?.student_id }}</h2>
            <p role="status">{{ reviewStatus }} · 达成 {{ totals.met }}/{{ totals.total }} 点</p>
          </div>
          <strong v-else-if="row.page">异常页 · 上传文件第 {{ row.page.upload_page_number }} 页</strong>
          <strong v-else-if="row.stage === 'scan_issue'">{{ row.submission?.missing_pages.length ? `缺少第 ${row.submission.missing_pages.join('、')} 页` : '需要核对' }}</strong>
          <strong v-else-if="row.stage === 'unjudged'">整卷 {{ paper?.question_count ?? 0 }} 题 · {{ paper?.criterion_point_count ?? 0 }} 个判定点</strong>
          <strong v-else>{{ row.label }}</strong>
          <PopoverRoot>
            <PopoverTrigger as-child>
              <AppButton variant="ghost" size="small" aria-label="训练复核快捷键">
                <template #leading><Keyboard :size="16" aria-hidden="true" /></template>快捷键
              </AppButton>
            </PopoverTrigger>
            <PopoverPortal>
              <PopoverContent class="ledger-shortcut-help fx-popover" aria-label="训练复核快捷键" align="start" :side-offset="8">
                <dl>
                  <dt><kbd>J</kbd> / <kbd>K</kbd></dt>
                  <dd>下一位 / 上一位学生</dd>
                  <dt><kbd>Tab</kbd> / <kbd>Shift+Tab</kbd></dt>
                  <dd>下一个 / 上一个待复核点</dd>
                  <dt><kbd>1</kbd> / <kbd>2</kbd> / <kbd>3</kbd></dt>
                  <dd>达成 / 未达成 / 无法辨认</dd>
                </dl>
                <p>先聚焦待复核点即可用 Tab 切换。数字键用于当前判定点。</p>
              </PopoverContent>
            </PopoverPortal>
          </PopoverRoot>
        </div>
        <div v-if="canPublish || hasNext" class="ledger-actions">
          <AppButton v-if="canPublish" ref="publishButton" size="small" :variant="row.stage === 'review' ? 'secondary' : 'primary'"
            :disabled="editingDisabled" :loading="row.record?.busy === 'publish'" loading-label="正在更新掌握度" @click="emit('publish')">
            {{ row.stage === 'review' ? `仅更新已完成的 ${totals.completed} 题` : '确认并更新掌握度' }}
          </AppButton>
          <AppButton v-if="hasNext" size="small" :variant="row.stage === 'done' ? 'primary' : 'secondary'" @click="emit('next')">下一份待处理</AppButton>
        </div>
      </div>
      <div v-if="(assessment && !showRequestActions) || (feedback && showReview) || row.stage === 'review' || staleFeedback" class="ledger-tools">
        <nav v-if="feedback && showReview" class="ledger-view-tabs" aria-label="台账内容">
          <button type="button" :aria-pressed="!showFeedback" @click="emit('view', 'points')">逐点结果</button>
          <button ref="feedbackTab" type="button" :aria-pressed="showFeedback" @click="emit('view', 'feedback')">掌握度变化</button>
        </nav>
        <div v-if="assessment && !showRequestActions" class="ledger-request-meta">
          <span>已记录 {{ assessment.request_count }} 次模型请求</span>
          <AppHelpTooltip label="请求详情">
            <p>{{ requestDetails }}</p>
            <p v-if="assessment.status === 'succeeded' && assessment.action_message">{{ assessment.action_message }}</p>
          </AppHelpTooltip>
        </div>
        <p v-if="staleFeedback" class="ledger-feedback-stale m-0 text-(--color-warning)" role="status">判定已修改，需重新确认并更新掌握度</p>
        <TCheckbox v-if="row.stage === 'review' && !showFeedback" class="only-pending" :checked="onlyPending" @change="checked => emit('onlyPending', checked)">只看待复核</TCheckbox>
      </div>
      <p v-if="row.record?.error && !showRequestActions" role="alert" class="ledger-error">{{ row.record.error }}</p>
    </header>
    <div ref="body" v-content-change="row.id + ':' + (row.record?.view ?? '')" class="return-ledger__body">
      <TrainingScanIssueForm v-if="row.page" :key="row.id" :batch="batch" :page="row.page" :busy="busy" @resolve="(action, id, n) => emit('resolve', action, id, n)" />
      <div v-else-if="row.stage === 'scan_issue'"><p>{{ row.submission?.issue_codes.map(issueLabel).join('；') }}</p><p>补传扫描件，或在异常页中匹配到这一份</p><AppButton class="is-danger" variant="ghost" :disabled="busy" @click="emit('cancel')">取消这份提交</AppButton></div>
      <div v-else-if="row.stage === 'running'" class="ledger-running">
        <div v-for="n in 3" :key="n" class="ledger-skeleton" aria-hidden="true" />
        <p>{{ row.record?.message || assessment?.action_message || '正在等待判定结果' }}</p>
        <AppButton variant="secondary" :disabled="Boolean(row.record?.busy) || busy" @click="emit('query')">重新查询</AppButton>
        <AppButton v-if="assessment" variant="ghost" :disabled="Boolean(row.record?.busy) || busy" @click="emit('recover')">本地恢复判定</AppButton>
      </div>
      <p v-else-if="row.stage === 'cancelled'">这一份没有计入本次回收</p>
      <AppButton v-else-if="row.stage === 'unknown'" variant="secondary" :disabled="busy"
        :loading="row.record?.loading" loading-label="正在读取判定记录" @click="emit('query')">重新读取</AppButton>
      <template v-else-if="assessment">
        <p v-if="assessment.action_message && assessment.status !== 'succeeded' && !showRequestActions" class="ledger-action">{{ assessment.action_message }}</p>
        <AppButton v-if="recoverable && row.stage !== 'failed'" variant="secondary" :disabled="editingDisabled" @click="emit('recover')">{{ recoverLabel }}</AppButton>
        <AppButton v-else-if="canRetry && ['failed', 'cancelled'].includes(assessment.status) && row.stage === 'review'" variant="secondary" :disabled="editingDisabled" @click="emit('assess', 'retry')">教师确认后重试一次（1 次请求）</AppButton>
        <StatePanel v-if="showReview && !showFeedback && frozenLoad === 'loading'" compact kind="loading" title="正在读取试卷题目" />
        <StatePanel v-if="showReview && !showFeedback && frozenLoad === 'error'" compact kind="error" title="试卷题目暂时无法显示" retry-label="重新读取题目" @retry="reloadItems++" />
        <TrainingFeedbackSheet v-if="feedback && showFeedback" :key="row.id" :feedback="feedback" :busy="editingDisabled" @replay="emit('replay')" @withdraw="emit('withdraw')" @open-draft="emit('openDraft', $event)" />
        <ol v-else-if="['review', 'update', 'done', 'failed'].includes(row.stage)" class="ledger-questions"><li v-for="q in questions" :key="q.task_item_code">
          <header class="question-heading">
            <strong class="question-number">第 {{ q.item_order }} 题</strong>
            <span class="point-dots"><i v-for="p in assessment.questions.find(item => item.task_item_code === q.task_item_code)?.review_points" :key="p.point_id" :class="[`is-${p.state || 'missing'}`, { 'is-pending': needsReview(p) }]" :title="needsReview(p) ? `待复核 · ${stateLabel(p.state)}` : stateLabel(p.state)" /></span>
            <span class="question-meta">{{ q.met_count }}/{{ q.total_count }} 点</span>
            <div class="question-actions">
              <QuestionAnswerPreview v-if="itemBlocks(q)?.answer_blocks?.length" caption="答案" :title="`第 ${q.item_order} 题 · 参考答案`"
                :question="{ rich_content: itemBlocks(q) }" />
              <AppButton variant="ghost" class="ledger-sheet-link" @click="emit('viewInSheet', q.item_order)">在答卷中查看</AppButton>
            </div>
          </header>
          <QuestionContentRenderer v-if="itemBlocks(q)?.question_blocks?.length" :blocks="itemBlocks(q)!.question_blocks" class="ledger-stem" />
          <article v-for="p in q.review_points" :key="p.point_id" class="ledger-point" :class="{ 'is-pending': needsReview(p) }" :data-point-key="key(q, p)" :data-pending="needsReview(p)" tabindex="-1" :aria-label="`第 ${q.item_order} 题 · ${p.content}`">
            <div class="point-text">
              <button type="button" class="point-content app-disclosure app-disclosure--caret app-disclosure--row"
                :aria-expanded="Boolean(expanded[key(q, p)])"
                @click="expanded[key(q, p)] = !expanded[key(q, p)]">
                <QuestionHtmlBlock class="point-content__label fx-disclosure-clamp" :class="{ 'is-clamped': !expanded[key(q, p)] }" :text="p.content" inline wrap />
              </button>
              <small v-if="p.evidence">
                {{ p.teacher_locked ? '依据：' : 'AI：' }}<QuestionHtmlBlock :text="p.evidence" inline wrap />
              </small>
              <small v-if="p.teacher_locked && p.teacher_reason">
                教师：<QuestionHtmlBlock :text="p.teacher_reason" inline wrap />
              </small>
              <span v-if="needsReview(p)" class="point-warning">{{ pendingLabel(p) }}</span>
            </div>
            <div class="point-controls">
              <div class="app-segmented point-segments">
                <button v-for="state in states" :key="state" type="button" :data-final-state="state"
                  :aria-label="`${p.content}：${stateLabel(state)}`" :aria-pressed="!needsReview(p) && p.state === state"
                  :disabled="editingDisabled" @click="emit('lock', q, p, state)">{{ stateLabel(state) }}</button>
              </div>
              <small>{{ p.teacher_locked ? '教师已锁定' : manualRun ? '人工判定' : 'AI' }}</small>
              <small v-if="notes[key(q, p)]" role="status">备注未保存</small>
              <details class="point-menu" @keydown.esc.stop.prevent="closeMenu">
                <summary class="app-icon-button" data-variant="ghost" data-size="small" aria-label="判定点更多操作">
                  <Ellipsis :size="16" aria-hidden="true" />
                </summary>
                <div>
                  <AppButton variant="ghost" :disabled="editingDisabled" @click="emit('lock', q, p, 'uncertain')">标为不确定</AppButton>
                  <label>加备注
                    <input class="app-input" :value="notes[key(q, p)] || ''" maxlength="500" :disabled="editingDisabled"
                      @input="emit('note', key(q, p), ($event.target as HTMLInputElement).value)">
                    随本点下次判定修改保存
                  </label>
                </div>
              </details>
            </div>
            <label v-if="p.state === 'not_met'" class="point-impact">失分影响
              <AppSelect v-select-input :value="p.learning_impact || 'unknown'" :disabled="editingDisabled" aria-label="本点失分影响"
                @change="emit('lock', q, { ...p, learning_impact: $event as 'local' | 'method' | 'unknown' }, 'not_met')">
                <TOption value="local" label="局部失误" /><TOption value="method" label="方法问题" /><TOption value="unknown" label="暂不能确定" />
              </AppSelect>
            </label>
            <span v-if="row.record?.busy === key(q, p)" class="point-saving">正在保存…</span>
          </article><p v-if="!q.review_points.length && q.review_status !== 'completed'" class="point-warning">本题缺少判定点，仍需教师处理。</p>
        </li></ol>
      </template>
      <p v-if="row.record?.message && !showFeedback && row.stage !== 'running'" role="status" class="ledger-notice">{{ row.record.message }}</p>
    </div>
    <footer v-if="showRequestActions" class="return-ledger__footer">
      <div v-if="assessment" class="ledger-request-meta">
        <span>已记录 {{ assessment.request_count }} 次模型请求</span>
        <AppHelpTooltip label="请求详情"><p>{{ requestDetails }}</p></AppHelpTooltip>
      </div>
      <p v-if="assessment?.action_message" class="ledger-action" role="status">{{ assessment.action_message }}</p>
      <p v-if="row.record?.error" role="alert" class="ledger-error">{{ row.record.error }}</p>
      <div v-if="row.stage === 'unjudged'" class="ledger-assess-actions"><AppButton variant="primary" :disabled="editingDisabled" @click="emit('assess', 'assess')">判定这一份（1 次模型请求）</AppButton><AppButton variant="secondary" :disabled="editingDisabled" @click="emit('assess', 'manual')">人工判定（不调用模型）</AppButton></div>
      <AppButton v-else-if="recoverable" variant="secondary" :disabled="editingDisabled" @click="emit('recover')">{{ recoverLabel }}</AppButton>
      <AppButton v-else-if="canRetry" variant="secondary" :disabled="editingDisabled" @click="emit('assess', 'retry')">教师确认后重试一次（1 次请求）</AppButton>
    </footer>
  </section>
</template>
<style scoped>
.point-impact{display:flex;align-items:center;gap:var(--space-2);font-size:var(--font-size-caption);flex-wrap:wrap}.ledger-point:has(.point-impact){flex-wrap:wrap}.point-impact :deep(select){font-size:var(--font-size-caption)}
.ledger-stem{margin-top:var(--space-2);font-size:var(--font-size-caption)}.ledger-sheet-link{flex:none;font-size:var(--font-size-caption)}
.return-ledger{display:flex;flex-direction:column;min-width:0;min-height:0;overflow:hidden;border:1px solid var(--color-border-default);border-radius:var(--radius-panel);background:var(--color-bg-surface);font-size:var(--font-size-dense)}
.return-ledger__header{flex:none;padding:var(--space-3);border-bottom:1px solid var(--color-border-subtle)}
.ledger-heading,.ledger-tools{display:flex;align-items:center;justify-content:space-between;gap:var(--space-2);flex-wrap:wrap}
.ledger-title{display:flex;align-items:baseline;gap:var(--space-2);min-width:0;flex-wrap:wrap}
.ledger-student{min-width:0;overflow-wrap:anywhere}
.ledger-student h2{margin:0;font-size:var(--font-size-body);font-weight:var(--font-weight-semibold)}
.ledger-student p{margin:var(--space-1) 0 0;color:var(--color-text-secondary);font-size:var(--font-size-caption)}
.ledger-actions{display:flex;flex-wrap:wrap;gap:var(--space-1);margin-left:auto}
.ledger-tools{margin-top:var(--space-2)}
.only-pending{margin-left:auto;font-size:var(--font-size-caption)}
.ledger-request-meta{display:flex;align-items:center;gap:var(--space-1);color:var(--color-text-secondary);font-size:var(--font-size-caption)}
:global(.ledger-shortcut-help){
  z-index:80;
  max-inline-size:min(320px, calc(100vw - 24px));
  padding:var(--space-3);
  border:1px solid var(--color-border-default);
  border-radius:var(--radius-control);
  background:var(--color-bg-surface);
  color:var(--color-text-secondary);
  box-shadow:var(--shadow-overlay);
  font-size:var(--font-size-caption);
}
.ledger-shortcut-help dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--space-2) var(--space-3);margin:0}
.ledger-shortcut-help dd,.return-ledger__footer p{margin:0}
.ledger-shortcut-help p{margin:var(--space-2) 0 0;line-height:var(--line-height-body)}
.ledger-shortcut-help kbd{padding-inline:var(--space-1);border-radius:var(--radius-control);background:var(--color-bg-subtle);color:var(--color-text-primary)}
summary{cursor:pointer}
.ledger-view-tabs{display:flex;gap:var(--space-4)}.ledger-view-tabs button{padding:var(--space-2) 0;border:0;border-bottom:2px solid transparent;background:transparent;font:inherit;color:var(--color-text-secondary);cursor:pointer}.ledger-view-tabs button[aria-pressed=true]{border-color:var(--color-accent);color:var(--color-accent)}
.return-ledger__body{flex:1;min-height:0;overflow-y:auto;padding:var(--space-3)}.return-ledger__body>div>p{line-height:var(--line-height-body);color:var(--color-text-secondary)}.stale-feedback{padding:var(--space-2);border:1px solid var(--color-warning-mark);background:var(--color-warning-subtle);color:var(--color-warning);border-radius:var(--radius-control);font-size:var(--font-size-caption)}.ledger-action{color:var(--color-text-secondary);line-height:var(--line-height-body)}
.ledger-questions{padding:0;margin:0;list-style:none}.ledger-questions>li{padding-block:var(--space-3);border-bottom:1px solid var(--color-border-subtle)}.ledger-questions>li:first-child{padding-top:0}.ledger-questions header{display:flex;gap:var(--space-2);align-items:center}.ledger-questions header>span:last-child{margin-left:auto;font-size:var(--font-size-caption);color:var(--color-text-muted)}.point-dots{display:flex;gap:3px;flex-wrap:wrap}.point-dots i{width:8px;height:8px;border-radius:50%;background:var(--color-text-muted)}.point-dots .is-met{background:var(--color-success)}.point-dots .is-not_met{background:var(--color-danger)}.point-dots .is-unreadable{background:var(--color-info)}.point-dots .is-uncertain{background:var(--color-warning-mark)}.point-dots .is-pending{background:transparent;border:2px solid var(--color-warning-mark)}
.ledger-point{position:relative;display:flex;gap:var(--space-2);padding:var(--space-2);margin-top:var(--space-2);border:1px solid transparent;border-radius:var(--radius-control)}
.ledger-point.is-pending{border-color:color-mix(in srgb,var(--color-warning-mark) 55%,transparent);background:color-mix(in srgb,var(--color-warning-subtle) 55%,white)}
.ledger-point:focus{outline:2px solid var(--color-accent);outline-offset:1px}
.point-text{min-width:0;flex:1}
.point-content {
  display: flex;
  align-items: baseline;
  width: 100%;
  background: transparent;
  border: 0;
  color: var(--color-text-primary);
  font: inherit;
  font-size: var(--font-size-caption);
  line-height: var(--line-height-body);
  text-align: left;
  cursor: pointer;
}
.point-content::before { flex-shrink: 0; }
.point-content__label { --disclosure-lines: 2; }
.point-text small{display:block;margin-top:var(--space-1);font-size:var(--font-size-caption);color:var(--color-text-muted);line-height:var(--line-height-body);overflow-wrap:anywhere}
.point-warning{display:block;color:var(--color-warning);font-size:var(--font-size-caption);margin-top:var(--space-1)}
.point-controls{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;align-content:start;gap:var(--space-1);flex:0 0 164px}.point-segments{width:100%}.point-segments>button{flex:1;min-width:0}.point-controls>small{color:var(--color-text-muted);font-size:var(--font-size-caption)}.point-menu{font-size:var(--font-size-caption)}.point-menu summary{padding:0 var(--space-1);list-style:none}.point-menu[open]{flex-basis:100%}.point-menu label{display:grid;gap:var(--space-1)}.point-menu input{width:100%;min-width:0;font-size:var(--font-size-caption)}.point-menu :deep(button){font-size:var(--font-size-caption)}.point-saving{position:absolute;bottom:-6px;right:var(--space-2);font-size:var(--font-size-caption);color:var(--color-accent);background:var(--color-bg-surface)}
.return-ledger__footer{flex:none;display:flex;flex-direction:column;gap:var(--space-2);padding:var(--space-3);border-top:1px solid var(--color-border-default);background:var(--color-bg-surface)}.ledger-assess-actions{display:flex;justify-content:space-between;gap:var(--space-2);flex-wrap:wrap}.ledger-error{margin:var(--space-2) 0 0;color:var(--color-danger);font-size:var(--font-size-caption);line-height:var(--line-height-body)}.ledger-notice{color:var(--color-text-secondary);font-size:var(--font-size-caption);line-height:var(--line-height-body)}.ledger-skeleton{height:45px;margin-bottom:var(--space-3);background:var(--color-bg-subtle);border-radius:var(--radius-control);animation:ledger-loading 1s ease infinite alternate}@keyframes ledger-loading{to{opacity:.4}}@media(prefers-reduced-motion:reduce){.ledger-skeleton{animation:none}}
@media(max-width:1023px){.return-ledger__body{max-height:65vh}.point-controls{flex-basis:180px}}@media(max-width:500px){.ledger-point{flex-wrap:wrap}.point-controls{flex-basis:100%}.point-segments{width:auto;flex:1}}
</style>
