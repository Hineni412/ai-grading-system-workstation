<script setup lang="ts">
import { computed, defineAsyncComponent, ref } from 'vue'
import { useRoute } from 'vue-router'
import { FileText } from '@lucide/vue'
import type { StepAttempt, TrainingOverview } from '../../api/training'
import type { CauseDetailTarget } from '../results-center/CauseDetailDrawer.vue'
import { shortNodeName } from './model'
import type { StepMember } from './step-trace'

const CauseDetailDrawer = defineAsyncComponent(() => import('../results-center/CauseDetailDrawer.vue'))
const props = defineProps<{ member: StepMember; overview: TrainingOverview; personal?: boolean }>()
const item = computed(() => props.member.item)
const route = useRoute()
const types = computed(() => new Map(props.overview.nodes.filter(n => n.kind === 'type')
  .map(n => [n.knowledge_key, shortNodeName(n)])))
const exams = computed(() => new Map(props.overview.exam_scope.sessions.map(s => [Number(s.session_id), s.session_name])))
const active = ref<{ session: number; name: string; target: CauseDetailTarget } | null>(null)
let trigger: HTMLElement | null = null
function restoreFocus() { trigger?.focus() }
function paper(event: StepAttempt, click: Event) {
  if (!event.session_id) return
  const { student, item } = props.member
  const id = Number(student.student_id)
  const name = exams.value.get(event.session_id) || '考试'
  const title = item.name + (event.lost ? ' · 独立失分' : ' · 完成')
  trigger = click.currentTarget as HTMLElement
  active.value = { session: event.session_id, name, target: {
    kind: 'roster', title, reason: title, initialId: id, questionId: event.question_id,
    students: [{ student_id: id, student_name: student.student_name, class_name: student.class_id,
      papers: [{ sessionId: event.session_id, sessionName: name, questionIds: [event.question_id] }] }],
  } }
}
function day(e: StepAttempt) {
  const date = new Date(e.occurred_at)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai' })
}
</script>

<template>
  <div class="attempts" :class="{ personal }">
    <dl class="counts">
      <div><dt>完成</dt><dd><b>{{ item.events.length - item.losses }}</b> 问</dd></div>
      <div><dt>独立失分</dt><dd><b>{{ item.losses }}</b> 问</dd></div>
      <div><dt>作答</dt><dd><b>{{ item.activities }}</b> 场</dd></div>
      <div><dt>失分</dt><dd><b>{{ item.failed }}</b> 场</dd></div>
    </dl>
    <h4 v-if="personal">作答明细 <small>最近在前 · 含已发布训练</small></h4>
    <ol>
      <li v-for="(event, index) in item.events" :key="index" :class="{ lost: event.lost }">
        <time :datetime="event.occurred_at">{{ day(event) }}</time>
        <strong>{{ event.lost ? '独立失分' : '完成' }}</strong>
        <span class="source">{{ event.session_id ? exams.get(event.session_id) || '考试' : '训练' }} · {{ event.question_id }}</span>
        <div class="related">
          <RouterLink v-for="key in event.type_keys.filter(k => types.has(k))" :key="key"
            :to="{ query: { ...route.query, focus: key } }">{{ types.get(key) }}</RouterLink>
        </div>
        <div class="paper">
          <button v-if="event.session_id" type="button"
            :aria-label="(exams.get(event.session_id) || '考试') + ' · ' + event.question_id + ' 原卷'"
            @click="paper(event, $event)">
            <FileText :size="14" aria-hidden="true" />原卷
          </button>
          <template v-else>
            <a v-for="([batch, page], i) in event.pages" :key="batch + '/' + page"
              :href="`/api/training/scan-batches/${encodeURIComponent(batch)}/pages/${encodeURIComponent(page)}/preview`"
              target="_blank" rel="noopener"><FileText :size="14" aria-hidden="true" />第 {{ i + 1 }} 页</a>
            <small v-if="!event.pages.length">暂无训练卷</small>
          </template>
        </div>
      </li>
    </ol>
    <CauseDetailDrawer v-if="active" :session-id="active.session" :session-name="active.name" :themes="[]"
      :target="active.target" :class-name="member.student.class_id || '未分班'" @close="active = null" @restore-focus="restoreFocus" />
  </div>
</template>

<style scoped>
.attempts { padding-block: 1px 8px; font-size: 12px; line-height: 1.55; }
.counts { display: grid; grid-template-columns: repeat(4, 1fr); margin: 0 0 5px; background: var(--color-bg-app);
  padding: 7px 0; border-radius: var(--radius-control); text-align: center; color: var(--muted-step); }
.counts > div + div { border-inline-start: 1px solid var(--rule-step); }
dd { margin: 0; }
dd b { color: var(--color-text-primary); font-size: 15px; font-weight: 600; }
ol { margin: 0; padding: 0; list-style: none; }
li { display: grid; grid-template-columns: minmax(0, 1fr) auto;
  align-items: baseline; gap: 2px 8px; padding-block: 8px; }
li + li { border-top: 1px dashed var(--rule-step); }
strong { color: var(--color-success); display: inline-flex; align-items: center; gap: 5px; font-weight: 500; }
strong::before { content: ''; width: 6px; height: 6px; background: currentColor; border-radius: var(--radius-circle); }
.lost strong { color: var(--color-danger); }
time, small { color: var(--muted-step); font-size: 12px; font-weight: 400; }
time { grid-column: 2; grid-row: 1; justify-self: end; }
strong { grid-column: 1; grid-row: 1; }
.source { grid-column: 1; grid-row: 2; font-weight: 500; }
.paper, .related { display: flex; align-items: baseline; gap: 4px 9px; flex-wrap: wrap; }
.related { grid-column: 1 / -1; grid-row: 3; }
.related:empty { display: none; }
.paper { grid-column: 2; grid-row: 2; justify-content: flex-end; }
button, a { display: inline-flex; align-items: center; gap: 3px; font: inherit; color: var(--accent-step); }
button { padding: 0; border: none; background: transparent; min-height: 0; cursor: pointer; }
button:hover, a:hover { text-decoration: underline; }
@container (min-width: 640px) {
  .attempts { font-size: 13px; }
  .counts { display: none; }
  .personal .counts { display: grid; padding: 15px 0; margin: 14px 0 18px; font-size: 13px; }
  .personal dd b { font-size: 22px; }
  h4 { margin: 0; padding-block: 6px 10px; border-bottom: 1px solid var(--rule-step); font-size: 14px; }
  h4 small { margin-inline-start: 8px; }
  li { grid-template-columns: 90px 84px minmax(0, 1.1fr) minmax(0, 1fr) minmax(72px, .45fr);
    padding-block: 12px; align-items: center; gap: 12px; }
  time, strong, .source, .related, .paper { grid-row: 1; grid-column: auto; justify-self: start; }
  .paper { grid-column: 5; justify-self: end; }
}
</style>
