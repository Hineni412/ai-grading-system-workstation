<script setup lang="ts">
import { computed } from 'vue'
import { ArrowRight, Calculator, ChevronRight, Focus, Lightbulb, ListChecks, Network, PenLine, ScanText } from '@lucide/vue'
import type { CauseTheme } from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import { subQuestionOf } from './results-overview'

const props = defineProps<{ theme: CauseTheme }>()
const emit = defineEmits<{ inspect: [questionId?: string]; question: [id: string] }>()
const icons = new Map([
  ['概念理解', Lightbulb], ['计算与化简', Calculator], ['审题与条件', ScanText],
  ['方法与思路', Network], ['过程与依据', ListChecks], ['书写与规范', PenLine],
])
const peak = computed(() => Math.max(1, ...props.theme.questions.map(q => q.count)))
const repeatPercent = computed(() => props.theme.repeat_count * 100 / Math.max(1, props.theme.student_count))
const single = computed(() => props.theme.questions.length === 1 ? props.theme.questions[0] : null)

function questionLabel(id: string, full = false) {
  const part = subQuestionOf(id)
  const number = /^Q(\d+)$/.exec(part?.parentId ?? id)?.[1]
  if (!number) return id
  if (!part) return full ? `第 ${number} 题` : number
  return full ? `第 ${number} 题第 ${part.index} 问` : `${number}(${part.index})`
}
</script>

<template>
  <section class="distribution" aria-label="选中错因的分布">
    <header>
      <span class="symbol"><component :is="icons.get(theme.category) ?? Lightbulb" :size="20" aria-hidden="true" /></span>
      <h2 aria-live="polite">{{ theme.theme }}</h2>
      <span class="category">{{ theme.category }}</span>
    </header>

    <div class="composition">
      <div class="ring" :style="{ '--repeat': repeatPercent + '%' }">
        <strong>{{ theme.student_count }}</strong>涉及人数
      </div>
      <div class="legend">
        <div><i />只错一次 <span><b>{{ theme.student_count - theme.repeat_count }}</b> 人</span></div>
        <div><i class="repeat" />反复出错 <span><b>{{ theme.repeat_count }}</b> 人</span></div>
        <small>跨题 {{ theme.within_count }} 人 · 跨考 {{ theme.earlier_count }} 人</small>
      </div>
    </div>

    <div class="questions">
      <header>
        <h3>出错题目</h3>
        <span v-if="theme.questions.length">{{ single ? '集中在 1 题' : `分布在 ${theme.questions.length} 题` }}</span>
      </header>
      <button v-if="single" type="button" class="single" @click="emit('inspect', single.question_id)">
        <Focus :size="24" aria-hidden="true" />
        <span><b>{{ questionLabel(single.question_id, true) }}</b>{{ single.count }} 人在这一题出错</span>
        <ChevronRight :size="17" aria-hidden="true" />
      </button>
      <div v-else-if="theme.questions.length" class="columns" role="group" aria-label="各题出错人数">
        <button v-for="q in theme.questions" :key="q.question_id" type="button"
          :class="{ peak: q.count === peak }" :title="q.question_id"
          :aria-label="`${questionLabel(q.question_id, true)}，${q.count} 人，查看具体表现`"
          @click="emit('inspect', q.question_id)">
          <span class="plot">
            <b>{{ q.count }}</b>
            <i :style="{ height: q.count * 100 / peak + '%' }" />
          </span>
          <span class="qid">{{ questionLabel(q.question_id) }}</span>
        </button>
      </div>
      <p v-else>暂无题目分布</p>
      <AppButton v-if="single" size="small" variant="ghost" @click="emit('question', single.question_id)">
        去试题诊断看这题
      </AppButton>
    </div>
    <AppButton variant="primary" block @click="emit('inspect')">
      {{ theme.manifestations.length ? `查看 ${theme.manifestations.length} 处失分表现` : '查看涉及学生' }}
      <ArrowRight :size="16" aria-hidden="true" />
    </AppButton>
  </section>
</template>

<style scoped>
.distribution {
  display: flex;
  flex-direction: column;
  gap: var(--space-5);
  min-width: 0;
  font-size: var(--font-size-dense);
  color: var(--color-text-secondary);
}
header, .composition, .legend > div, .single { display: flex; align-items: center; gap: var(--space-2); }
h2, h3, b, strong { color: var(--color-text-primary); font-weight: var(--font-weight-semibold); }
h2, h3 { margin: 0; overflow-wrap: anywhere; }
h2 { font-size: var(--font-size-h2); line-height: var(--line-height-tight); }
h3 { font-size: var(--font-size-h3); }
header > span:last-child { margin-left: auto; font-size: var(--font-size-caption); flex: none; }
.symbol {
  display: grid;
  place-items: center;
  color: var(--color-accent);
  background: var(--color-accent-subtle);
  border-radius: var(--radius-panel);
  width: 36px;
  height: 36px;
  flex: none;
}
.composition { flex: 1; justify-content: center; gap: 9%; }
.ring {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  width: min(41%, clamp(126px, 18vh, 178px));
  aspect-ratio: 1;
  border-radius: 50%;
  font-size: var(--font-size-caption);
  background:
    radial-gradient(closest-side, var(--color-bg-surface) 77%, transparent 78%),
    conic-gradient(var(--repeat-color) var(--repeat), var(--once-color) 0);
}
.ring strong { font-size: var(--font-size-display); line-height: var(--line-height-tight); }
.legend { display: grid; gap: var(--space-3); width: min(48%, 170px); }
.legend i { width: 9px; height: 9px; border-radius: 50%; background: var(--once-color); }
.legend .repeat { background: var(--repeat-color); }
.legend span { margin-left: auto; white-space: nowrap; }
.legend b { font-size: var(--font-size-h2); }
.legend small { color: var(--color-text-muted); font-size: var(--font-size-caption); }
.questions {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  flex: 1.2;
  border-top: 1px solid var(--color-border-subtle);
  padding-top: var(--space-4);
}
.columns {
  flex: 1;
  display: flex;
  min-height: 145px;
  overflow-x: auto;
  scrollbar-width: thin;
  gap: 2px;
}
button {
  font: inherit;
  cursor: pointer;
  background: transparent;
  border: none;
  color: inherit;
  border-radius: var(--radius-control);
  padding: 0;
}
button:hover, button:focus-visible { background: var(--color-accent-subtle); }
button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
.columns button {
  display: flex;
  flex-direction: column;
  flex: 1 0 34px;
  padding: 28px 0 2px;
  font-variant-numeric: tabular-nums;
}
.plot {
  display: flex;
  flex-direction: column;
  justify-content: end;
  align-items: center;
  gap: var(--space-1);
  flex: 1 0 auto;
  width: 100%;
  height: 0;
  border-bottom: 1px solid var(--color-border-default);
}
.plot b { color: var(--color-text-secondary); }
.plot i {
  flex: none;
  width: min(55%, 38px);
  background: color-mix(in srgb, var(--once-color) 42%, var(--color-bg-surface));
  border-radius: var(--radius-tag) var(--radius-tag) 0 0;
}
.qid { align-self: center; padding: var(--space-1) 2px; white-space: nowrap; font-size: var(--font-size-caption); }
.columns :is(.peak, button:hover) i { background: var(--once-color); }
.columns :is(.peak, button:hover) :is(b, .qid) { color: var(--color-accent-active); font-weight: var(--font-weight-semibold); }
.single { flex: 1; min-height: 130px; justify-content: center; gap: var(--space-4); background: var(--color-bg-app); }
.single span { text-align: left; display: grid; gap: var(--space-1); overflow-wrap: anywhere; }
.single b { font-size: var(--font-size-h3); }
.single svg { color: var(--color-accent); flex: none; }
</style>
