<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { getCauseOverview, type CauseOverview, type CauseTheme } from '../../api/cause-overview'
import { fetchReviewItems } from '../../api/review'
import type { ResultsCenterStudent } from '../../api/results-center'
import AppButton from '../design-system/AppButton.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import CauseDetailDrawer, { type CauseDetailTarget } from './CauseDetailDrawer.vue'
import { classDisplayLabel, formatRate, formatScore } from './results-overview'
import {
  frequentLosses, questionCauses, repeatedThemes, standoutAnswer,
  type AnswerSample, type FindingsQuestion,
} from './overview-findings'

const props = defineProps<{
  sessionId: number
  scope: string | null
  revision?: number
  rows: FindingsQuestion[]
  students: ResultsCenterStudent[]
}>()
const emit = defineEmits<{
  locate: [qid: string]
  'open-student': [studentId: number, itemKey: string, event: MouseEvent]
}>()
const host = ref<HTMLElement>()
const visible = ref(false)
let observer: IntersectionObserver | undefined
onMounted(() => {
  observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) {
      visible.value = true
      observer?.disconnect()
    }
  })
  if (host.value) observer.observe(host.value)
})
onBeforeUnmount(() => observer?.disconnect())

const data = shallowRef<CauseOverview | null>(null)
const failed = ref(false)
const retry = ref(0)
const frequent = computed(() => frequentLosses(props.rows))
const themes = computed(() => data.value?.categories.flatMap(c => c.themes) ?? [])
const incidents = computed(() => frequent.value.map(row => ({
  row, causes: questionCauses(themes.value, row.questionId, props.students),
})))
const sample = computed(() => incidents.value.find(entry => entry.causes.length)?.causes[0]?.sample)
const repeated = computed(() => repeatedThemes(data.value, new Set(props.students.map(s => s.student_id))))
const standout = computed(() => standoutAnswer(props.students, props.rows, frequent.value))
const target = ref<CauseDetailTarget | null>(null)
const selectedTheme = ref<CauseTheme | null>(null)
const expanded = ref('')
let historyTrigger: HTMLElement | null = null

watch([visible, () => props.sessionId, () => props.scope, () => props.revision, retry,
  () => frequent.value.length > 0], async ([on, sessionId, scope, , , hasLoss], _, onCleanup) => {
  data.value = null
  failed.value = false
  target.value = null
  expanded.value = ''
  if (!on || !hasLoss) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await getCauseOverview(sessionId, scope, controller.signal)
    if (!controller.signal.aborted) data.value = result
  } catch {
    if (!controller.signal.aborted) failed.value = true
  }
}, { immediate: true })

const crop = ref('')
const cropFailed = ref(false)
watch([() => props.sessionId, () => sample.value?.item.review_item_id, () => props.revision],
  async ([sid, key], _, onCleanup) => {
    crop.value = ''
    cropFailed.value = false
    const entry = sample.value
    if (!entry || !key) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const items = await fetchReviewItems(sid, entry.item.question_id, {
        scope: 'all', studentId: entry.student.student_id, signal: controller.signal,
      })
      if (!controller.signal.aborted) crop.value = items.find(i => i.review_item_id === key)?.media.crop_url ?? ''
    } catch { /* 姓名入口仍可打开成绩抽屉，查看已有文字或得分。 */ }
  })

function openSample(s: AnswerSample, event: MouseEvent) {
  emit('open-student', s.student.student_id, s.item.review_item_id, event)
}
function openHistory(theme: CauseTheme, sid: number, event: MouseEvent) {
  selectedTheme.value = theme
  historyTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  target.value = { kind: 'student', studentId: sid }
}
function restoreFocus() {
  void nextTick(() => historyTrigger?.focus())
}
</script>

<template>
  <section ref="host" class="overview__section findings" aria-labelledby="overview-findings-title">
    <header class="overview__section-head">
      <h2 id="overview-findings-title" class="overview__title">这次值得留意</h2>
      <span class="findings__meta">{{ scope === null ? '全部班级' : classDisplayLabel(scope) }}</span>
    </header>
    <p v-if="!frequent.length" class="findings__meta">{{ rows.some(r => r.structure.resolved) ? '已出分的题目均为满分。' : '当前范围暂无已出分题目。' }}</p>
    <template v-else>
      <h3>未满分人数最多的{{ frequent.length === 2 ? '两题' : '一题' }}</h3>
      <div v-if="failed" role="status">已整理错因读取失败。
        <AppButton size="small" @click="retry++">重新读取</AppButton>
      </div>
      <article v-for="{ row, causes } in incidents" :key="row.questionId" class="findings__question">
        <div>
          <div class="findings__line">
            <strong>{{ row.questionId }}<template v-if="row.primaryType"> · {{ row.primaryType }}</template></strong>
            <span>{{ row.structure.partial + row.structure.zero }} / {{ row.structure.resolved }} 名已给分学生未满分 · 得分率 {{ formatRate(row.rate) }}</span>
            <AppButton variant="ghost" size="small" @click="emit('locate', row.questionId)">表中看这题</AppButton>
          </div>
          <ul v-if="causes.length">
            <li v-for="c in causes" :key="c.theme.key + c.reason">
              <b>{{ c.count }} 人</b>
              <QuestionHtmlBlock :text="c.reason" inline typeset-text />
              <AppButton variant="ghost" size="small" @click="openSample(c.sample, $event)">看{{ c.sample.student.student_name }}的作答</AppButton>
            </li>
          </ul>
          <p v-else class="findings__meta">{{ row.structure.zero }} 人得 0 分，{{ row.structure.partial }} 人部分得分。<template v-if="data">暂无可对应到学生作答的已整理错因。</template><template v-else-if="!failed && visible">正在读取已整理错因…</template></p>
        </div>
        <button v-if="sample && sample.item.question_id === row.questionId && crop && !cropFailed"
          class="findings__sample" type="button" @click="openSample(sample, $event)">
          <small>{{ sample.student.student_name }} · {{ classDisplayLabel(sample.student.class_name) }} · 本题作答</small>
          <img :src="crop" alt="查看这份作答" loading="lazy" @error="cropFailed = true">
        </button>
      </article>
      <small v-if="incidents.some(e => e.causes.length > 1)" class="findings__meta">各错因人数按学生去重，同一学生可能有多种错因。</small>
      <div v-for="group in repeated" :key="group.label" class="findings__repeat">
        <div class="findings__line">
          <strong>{{ group.label }}</strong><QuestionHtmlBlock :text="group.theme.theme" inline typeset-text />
          <AppButton variant="disclosure" size="small" :aria-expanded="expanded === group.label" @click="expanded = expanded === group.label ? '' : group.label">{{ group.members.length }} 人名单</AppButton>
        </div>
        <div v-if="expanded === group.label" class="findings__roster">
          <AppButton v-for="s in group.members" :key="s.student_id" variant="ghost" size="small" @click="openHistory(group.theme, s.student_id, $event)">
            {{ s.student_name }} · {{ s.question_ids.join('、') }}
          </AppButton>
        </div>
      </div>
    </template>
    <div v-if="standout" class="findings__line findings__repeat">
      <strong>作答亮点</strong><span>{{ standout.item.question_id }} · {{ standout.student.student_name }} · {{ standout.reason }}，得 {{ formatScore(standout.item.score_awarded) }} / {{ formatScore(standout.item.max_score) }} 分。</span>
      <AppButton variant="ghost" size="small" @click="openSample(standout, $event)">看作答</AppButton>
    </div>
    <CauseDetailDrawer v-if="selectedTheme && data" :session-id="sessionId" :session-name="data.session.name"
      :themes="[selectedTheme]" :target="target" :class-name="scope ?? ''" @close="target = null" @restore-focus="restoreFocus" />
  </section>
</template>

<style scoped>
.findings { display: grid; gap: var(--space-2, 8px); }
.findings h3 { margin: 0; font-size: var(--font-size-body); }
.findings p { margin: 4px 0; }
.findings__question { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 8px 0; border-bottom: 1px solid var(--color-border-subtle); }
.findings__line, .findings li, .findings__roster { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; }
.findings ul { margin: 4px 0 0; padding: 0; }
.findings li b { color: var(--color-accent); }
.findings__meta, .findings__line span { color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.findings__sample { flex: 0 1 30%; min-width: 160px; max-width: 340px; border: 1px solid var(--color-border-default); border-radius: 6px; text-align: left; padding: 6px; background: var(--color-bg-surface); cursor: pointer; }
.findings__sample small { color: var(--color-text-secondary); }
.findings__sample img { display: block; width: 100%; max-height: 100px; object-fit: contain; }
.findings__repeat { padding-top: 4px; }
</style>
