<script setup lang="ts">
import { computed, ref } from 'vue'
import { causeApi, type Context, type Missing, type Overview } from '../../api/cause-analysis'
import { getCauseOverview } from '../../api/cause-overview'
import { isMechanism } from './mechanisms'
import { historical, readable, useCauseRead } from './cause-workspace'
import AppDialog from '../design-system/AppDialog.vue'
const props = defineProps<{ mode: 'help' | 'missing' | 'methods' | 'links'; data: Overview; ctx: Context }>()
const emit = defineEmits<{
  close: []; paper: [m: Missing]; go: [key: string, q?: string]; reload: []
  inspect: [mode: 'missing' | 'methods']; history: []
}>()
const previous = computed(() => props.data.skill.filter(historical).length)
const titles = { help: '统计口径', missing: '未归因记录', methods: '消元解法待核对', links: '本场其他关联' }
const axes = { type: '题型', knowledge: '知识点', point: '判定点' }
const target = ref<keyof typeof axes>('type')
const reason = ref('')
const { value: missing, error } = useCauseRead(() => {
  const mode = props.mode
  if (mode === 'missing' || mode === 'methods') return signal => causeApi.missing(props.ctx, props.data.revision, signal, mode)
})
const { value: extra, error: failed } = useCauseRead(() => props.mode === 'links'
  ? signal => getCauseOverview(props.ctx.session, props.ctx.className || null, signal) : undefined)
const rows = computed(() => extra.value?.crosses?.filter(c => c.axis === target.value && isMechanism({ theme: c.mechanism })) || [])
const reasons = computed(() => [...new Set(missing.value?.missing.map(m => m.reason))])
const members = computed(() => new Map(missing.value?.members.map(m => [m.id, m])))
</script>

<template>
  <AppDialog open width="wide" :title="titles[mode]" class="c4-dialog" @update:open="emit('close')">
    <div class="c4 c4-extra">
      <p v-if="error || failed">{{ error || failed }} <button @click="emit('reload')">刷新统计</button></p>
      <template v-else-if="mode === 'help'">
        <div class="c4-line c4-wrap">
          <button v-if="data.missing" class="c4-link" @click="emit('inspect', 'missing')">未归因 {{ data.missing }} 条</button>
          <button v-if="data.methods" class="c4-link" @click="emit('inspect', 'methods')">解法待核 {{ data.methods }} 条</button>
          <button v-if="previous" class="c4-link" @click="emit('history')">本场未观测 {{ previous }} 项，展开历史失分</button>
        </div>
        <h3>本场及对比考试</h3>
        <p>采用当前最终分和可核对的逐步记录，按本场学生档案向前查询。只比较本册较早的考试，不含训练。普通扫描按登记时间，导入按考试日期。<span v-if="data.skipped">本场排除 {{ data.skipped }} 份缺考、异常或不完整的成绩。</span></p>
        <table><thead><tr><th>考试</th><th>日期</th><th>计分问</th><th>逐步记录</th><th>关联技能</th><th>独立失分</th><th>完成</th><th>明确机制</th><th>原卷</th><th>答题卡</th></tr></thead>
          <tbody><tr v-for="(exam, i) in data.exams" :key="exam.id"><td>{{ !i ? '本场 · ' : '' }}{{ exam.name }}</td><td>{{ exam.date.slice(0, 10) }}</td>
            <td v-for="k in ['items','steps','resolved','lost','done','known','scan','card']" :key="k">{{ data.coverage[i]?.[k] || '' }}</td></tr></tbody></table>
        <small>上表按学生和计分小问计数，各项可能重叠。原卷表示留有扫描页，答题卡表示有导入图像关联，具体笔迹以打开后为准。</small>
        <details><summary>哪些小问无法比较关键步骤</summary>
          <table><thead><tr><th>考试</th><th>待复核</th><th>仅导入成绩</th><th>教师仅改总分</th><th>无逐步记录</th><th>未定位技能</th><th>缺少独立证据</th></tr></thead>
            <tbody><tr v-for="(exam, i) in data.exams" :key="exam.id"><td>{{ exam.name }}</td>
              <td v-for="k in ['review','import_only','total','no_steps','no_target','unverified']" :key="k">{{ data.coverage[i]?.[k] || '' }}</td></tr></tbody></table>
          <small>每问只记首个原因，含只看结果的题。机制可单独统计。</small>
        </details>
        <h3>人数、跨题与跨场</h3>
        <p>步骤表的观测人数包含确认完成或独立失分的学生。错误类型沿用 17 项固定分类，只显示有失分记录的项。未作答、未完成和原因不明的记录不计入明确错因。同一学生在两道不同小问出现同一项计跨题，在本场和对比场次都失分计跨场，两者可以重叠。</p>
        <h3>本场改善</h3>
        <p>较早考试曾在同一步骤独立失分，本场有可靠完成证据且没有同一步骤失分或冲突。旧卷可用本步满分和算式核验操作。整题满分、未考查、缺少过程、沿用前错都不能证明改善。失误机制不判断改善。</p>
        <p>仅导入成绩的考试仍占所选范围。未归因表示没有可确认的错因，本场未观测表示没有足够的本场步骤证据。没有可比记录时收起对比列。</p>
        <p>解法待核表示无法确定实际消元方法，保留失分及有依据的机制。按相同关键步骤和失误机制跨题归组，具体错法可逐次查看。局部失误不推断整步失分。</p>
        <h3>基础卡点与跨册</h3>
        <p>同一学生在不同考试中，同一关键步骤反复出现有明确错因的独立失分，就记为跨场反复。不同失误机制分别计数。教材册次表示内容归属。</p>
        <h3>讲评与操作</h3>
        <p>加入讲评会保存到本场和当前班级的课堂讲评稿。↑ / ↓ 换行，W / S 换学生，Esc 返回。</p>
      </template>
      <template v-else-if="missing">
        <p v-if="mode === 'methods'">这些失分记录暂不计入具体消元方法。可对照评分要求和原卷核实，已确认的失误机制仍保留。</p>
        <select v-model="reason" aria-label="未归因原因"><option value="">全部原因</option><option v-for="r in reasons" :key="r">{{ r }}</option></select>
        <div v-for="m in missing.missing.filter(m => !reason || reason === m.reason)" :key="m.uid + m.q" class="c4-check">
          <div class="c4-line">
          <b>{{ members.get(m.uid)?.group }} · {{ members.get(m.uid)?.name }}</b>{{ m.q }}　{{ m.reason }}
          <button class="c4-link push" @click="emit('paper', { ...m, member: members.get(m.uid) })">看原卷 ›</button>
          </div>
          <template v-if="mode === 'methods'">
            <small v-if="readable(m.goal)">要求　{{ readable(m.goal) }}</small>
            <div v-if="readable(m.ink)">作答　{{ readable(m.ink) }}</div>
            <small v-if="readable(m.note)">批注　{{ readable(m.note) }}</small>
          </template>
        </div>
      </template>
      <template v-else-if="extra">
        <select v-model="target" aria-label="选择关联"><option v-for="(label, k) in axes" :key="k" :value="k">{{ label }} × 失误机制</option></select>
        <p v-if="!rows.length">当前没有对应关联记录。</p>
        <div v-for="(r, i) in rows" :key="i" class="c4-line c4-wrap">
          <b>{{ r.label }}</b> · {{ r.mechanism }}　{{ r.student_count }} 人
          <button v-for="q in r.questions" :key="q.question_id" class="c4-chip" @click="emit('go', r.mechanism, q.question_id)">{{ q.question_id }} ›</button>
        </div>
      </template>
      <p v-else>正在读取…</p>
    </div>
  </AppDialog>
</template>
