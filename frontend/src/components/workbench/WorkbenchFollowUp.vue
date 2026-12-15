<script setup lang="ts">
import { computed, ref } from 'vue'
import { BookOpenCheck, Clock3, ChevronRight } from '@lucide/vue'
import type { TrainingCheck } from '../../api/workbench'
import { questionLabel, type Highlights } from './workbench-report'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { classDisplayLabel } from '../results-center/results-overview'

const props = defineProps<{ name: string; data: Highlights; checks: TrainingCheck[] }>()
defineEmits<{ open: [path: string] }>()
const open = defineModel<boolean>('open', { required: true })
const selected = ref(0)
const cause = computed(() => props.data.follow!)
const groups = computed(() => {
  const checks = new Map(props.checks.filter(c => c.skill === cause.value.skill?.key).map(c => [c.student_id, c]))
  const people = cause.value.students.map(id => {
    const s = props.data.scope.studentsById.get(id)!
    const check = checks.get(id)
    return { id, label: [classDisplayLabel(s.class_name ?? ''), s.student_name, s.student_code].filter(Boolean).join(' · '),
      check, status: check ? check.met ? 0 : 1 : 2 }
  })
  return ['已达成', '未达成', '暂无新证据'].map((label, i) => ({ label, members: people.filter(p => p.status === i) }))
})
const missing = computed(() => groups.value[2]!.members.length)
const unmet = computed(() => groups.value[1]!.members.length)
function show(i: number) { selected.value = i; open.value = true }
</script>
<template>
  <aside class="workbench-panel workbench-side follow">
    <header class="workbench-panel-heading"><h2>上次讲评跟进</h2>
      <AppHelpTooltip label="跟进依据">
        取最近考试中同学期上一场已完成复核的扫描考试。只看该场创建后，直接对应同一关键步骤的最新已发布训练判定。
        未达成不代表重复同一种错法，缺少对应记录或同一时间判定不一致时暂不判断。
      </AppHelpTooltip>
    </header>
    <p>{{ name }} · 第 {{ cause.questions.map(questionLabel).join('、') }} 题</p>
    <div class="source"><BookOpenCheck :size="17" />上次有 {{ cause.students.length }} 人出现同类失误</div>
    <h3>{{ cause.title }}</h3>
    <div class="strip" aria-hidden="true">
      <template v-for="(g, i) in groups" :key="i">
        <i v-for="p in g.members" :key="p.id" :data-status="i" />
      </template>
    </div>
    <div class="legend">
      <button v-for="(g, i) in groups" :key="i" type="button" :disabled="!g.members.length" @click="show(i)">
        <i :data-status="i" />{{ g.label }} <b>{{ g.members.length }} 人</b>
      </button>
    </div>
    <div class="feedback">
      <b>{{ unmet ? unmet + ' 人最近一次训练未达成' : missing === cause.students.length ? '暂无可对照的训练判定' : '有新判定的学生均已达成' }}</b>
      <p v-if="unmet">可先核对这 {{ unmet }} 人在「{{ cause.skill?.label }}」这一步的作答。</p>
      <p v-if="missing">{{ missing }} 人暂无新证据，暂不判断是否达成。</p>
      <AppButton variant="ghost" size="small" @click="show(unmet ? 1 : missing ? 2 : 0)">查看跟进名单<ChevronRight :size="14" /></AppButton>
    </div>
    <p class="foot"><Clock3 :size="15" />本场复核完成后，这里将显示本场错因。</p>
    <AppDialog v-model:open="open" title="上次讲评跟进" :description="name + ' · ' + cause.title">
      <div class="legend">
        <AppButton v-for="(g, i) in groups" :key="i" size="small" :variant="selected === i ? 'primary' : 'secondary'"
          @click="selected = i">{{ g.label }} {{ g.members.length }} 人</AppButton>
      </div>
      <p v-for="p in groups[selected]?.members" :key="p.id" class="person">{{ p.label }}<b>{{ p.check?.date }}</b></p>
      <p v-if="!groups[selected]?.members.length">这一组没有学生。</p>
      <template #footer><AppButton @click="$emit('open', '/training/papers')">查看训练卷</AppButton></template>
    </AppDialog>
  </aside>
</template>
<style scoped>
.follow { display:flex; flex-direction:column; overflow-wrap:anywhere; }
header, .person { justify-content:space-between; }
.source, .foot, .person, .legend, .legend button, .strip { display:flex; align-items:center; gap:6px; }
.legend { flex-wrap:wrap; justify-content:space-between; margin:10px 0; }
.legend button:not(.app-button) { padding:3px 0; font-size:12px; border:0; color:var(--color-text-secondary); background:none; cursor:pointer; }
.legend button:enabled:hover { color:var(--color-accent); }
.source, p { margin:0; color:var(--color-text-secondary); font-size:13px; line-height:1.7; }
.source { margin-top:24px; }
h3 { font-weight:600; margin:6px 0 15px; font-size:18px; }
.strip { gap:3px; }
i { width:8px; height:8px; border-radius:4px; background:#cdd3e1; }
[data-status="0"] { background:#45b5a1; }
[data-status="1"] { background:#eab05b; }
.strip i { height:16px; width:auto; flex:1; }
.feedback { margin:10px 0 16px; padding:15px; border-radius:12px; background:var(--color-bg-subtle); }
.feedback p { margin-top:5px; }
.feedback button { margin:6px 0 0 -8px; }
.foot, .person { margin-top:auto; border-top:1px solid var(--color-border-subtle); padding-top:13px; }
.person { padding-bottom:9px; }
</style>
