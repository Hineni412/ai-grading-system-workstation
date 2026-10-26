<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { EntranceProfileReport } from '../../api/question-bank'
import type { TrendCitation, TrendKind, TrendStatistics } from '../../api/entrance-trends'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import BackButton from '../design-system/BackButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import EntranceTrendDifficulty from './EntranceTrendDifficulty.vue'
import EntranceTrendEvidence from './EntranceTrendEvidence.vue'
import { useEntranceTrendReport } from './useEntranceTrendReport'

const props = defineProps<{ profile: EntranceProfileReport | null; initialVolumeId?: string | null }>()
const emit = defineEmits<{ close: [] }>()
const { workspace, loading, preparing, submitting, error, preview, confirmOpen, pendingRequest,
  running, failure, job, load, prepare, submit } = useEntranceTrendReport()
const report = computed(() => workspace.value?.report)
const selectedVolume = ref(props.initialVolumeId || '')
const activeInsight = ref(0)
const citation = ref<TrendCitation | null>(null)
const titleElement = ref<HTMLElement | null>(null)
onMounted(() => titleElement.value?.focus({ preventScroll: true }))
const KIND: Record<TrendKind, string> = { stable: '持续出现', changed: '观察到变化', uncertain: '仍需核对' }
const RELATION = { direct: '本学期可练', prerequisite: '为后续打基础', review: '联系旧知识' }
const statistics = computed<Pick<TrendStatistics, 'papers' | 'occurrences' | 'structure'>>(() => {
  if (report.value) return report.value.statistics
  const profile = props.profile
  return { papers: profile?.reference.used ?? [], structure: profile?.structure ?? {},
    occurrences: (profile?.positions ?? []).flatMap(p => Object.entries(p.cells).filter(([, c]) => Boolean(c)).map(([id, c]) => ({
      paper_id: Number(id), question_id: c.question_id, number: c.number, position: c.position,
      form: p.form, points: c.points, difficulty: c.difficulty,
    }))) }
})
const papers = computed(() => [...statistics.value.papers].sort((a, b) => (a.year ?? 0) - (b.year ?? 0)))
const years = computed(() => papers.value.map(p => p.year))
const questionCount = computed(() => new Set(statistics.value.occurrences.map(r => r.question_id)).size)
const volumes = computed(() => report.value?.statistics.curriculum ?? [])
watch(volumes, values => {
  if (values.length && !values.some(v => v.id === selectedVolume.value)) selectedVolume.value = values[0]!.id
}, { immediate: true })
const volume = computed(() => volumes.value.find(v => v.id === selectedVolume.value))
const teaching = computed(() => report.value?.analysis.teaching.filter(t => t.volume_id === selectedVolume.value) ?? [])
const insight = computed(() => report.value?.analysis.insights[activeInsight.value])
const createdAt = computed(() => report.value ? new Date(report.value.created_at).toLocaleString('zh-CN', { hour12: false }) : '')
const forms = ['选择', '填空', '解答']
function sourceLabel(c: TrendCitation) {
  return statistics.value.occurrences.filter(r => r.question_id === c.question_id).map(r => {
    const p = papers.value.find(p => p.id === r.paper_id)
    return `${p?.year} · 第 ${r.number} 题`
  }).join(' / ')
}
function chapterName(id: string) { return volume.value?.chapters.find(c => c.id === id)?.title ?? id }
function share(paperId: number, form: string) {
  const structure = statistics.value.structure[String(paperId)]
  const total = forms.reduce((sum, f) => sum + (structure?.[f]?.points ?? 0), 0)
  return `${total ? (structure?.[form]?.points ?? 0) / total * 100 : 0}%`
}
</script>

<template>
  <section class="entrance-trend-report" aria-labelledby="entrance-trend-report-title">
    <nav class="trend-toolbar" aria-label="报告操作">
      <BackButton label="中考考情" @click="emit('close')" />
      <AppButton v-if="pendingRequest" :loading="submitting" @click="submit(true)">继续原请求</AppButton>
      <AppButton v-else :variant="report ? 'secondary' : 'primary'" :loading="preparing"
        :disabled="loading || running || years.length < 2" @click="prepare">{{ report ? '更新分析' : '生成分析' }}</AppButton>
    </nav>
    <div v-if="error" class="trend-message trend-message--error" role="alert">{{ error }} <AppButton v-if="!workspace" size="small" @click="load">重新读取</AppButton></div>
    <div v-if="running" class="trend-message" role="status"><strong>正在生成补充报告</strong><span>{{ job?.detail || '任务在后台运行，可以返回原页面继续工作。' }}</span></div>
    <div v-else-if="failure" class="trend-message trend-message--warning" role="status">{{ failure }}</div>
    <div v-if="workspace?.stale" class="trend-message trend-message--warning" role="status">题库资料已更新。下方保留上次生成时的报告与统计，点击“更新分析”可重新确认生成范围。</div>
    <header class="trend-hero">
      <span class="trend-eyebrow">中考考情 · 补充报告</span>
      <h2 id="entrance-trend-report-title" ref="titleElement" tabindex="-1">{{ years.length === 3 ? '三年' : '近年' }}中考变化，如何落到教学</h2>
      <p class="trend-source-line">{{ years.join(' / ') }} · 深圳数学 · {{ papers.length }} 套参照卷 · {{ questionCount }} 道题<template v-if="report"> · 保存于 {{ createdAt }}</template></p>
      <template v-if="report"><h3>{{ report.analysis.headline }}</h3><p class="trend-hero__summary">{{ report.analysis.summary }}</p></template>
      <p v-else class="trend-hero__summary">将三年试题按考查任务对照，找出持续要求与具体变化，再形成各学期可用的课堂建议。每条判断都能打开题目核对。</p>
    </header>
    <StatePanel v-if="loading && !workspace" kind="loading" title="正在读取已保存的报告" />
    <template v-else>
      <section class="trend-structure" aria-label="各年题量与分值">
        <div v-for="p in papers" :key="p.id" class="trend-structure__year">
          <div><strong>{{ p.year }}</strong><span>{{ p.question_count }} 题 · {{ p.total_points }} 分<small v-if="p.is_recall"> · 回忆版</small></span></div>
          <div class="trend-structure__bar" aria-hidden="true"><span v-for="(form, index) in forms" :key="form" :class="`form-${index}`" :style="{ width: share(p.id, form) }" /></div>
          <p><span v-for="form in forms" :key="form">{{ form }} {{ statistics.structure[String(p.id)]?.[form]?.count ?? 0 }} 题 / {{ statistics.structure[String(p.id)]?.[form]?.points ?? 0 }} 分</span></p>
        </div>
      </section>
      <section v-if="report" class="trend-findings" aria-labelledby="trend-findings-title">
        <header class="trend-section-heading"><div><span class="trend-eyebrow">AI 解读 · 可查依据</span><h3 id="trend-findings-title">先抓住这些变化</h3></div><p>点击一条结论，展开依据与适用边界。</p></header>
        <div class="trend-findings__choices">
          <button v-for="(item, index) in report.analysis.insights" :key="index" type="button" :aria-pressed="activeInsight === index"
            aria-controls="trend-active-insight" @click="activeInsight = index">
            <span class="trend-kind" :class="`is-${item.kind}`">{{ KIND[item.kind] }}</span><strong>{{ item.title }}</strong><span aria-hidden="true">{{ activeInsight === index ? '−' : '+' }}</span>
          </button>
        </div>
        <div v-if="insight" id="trend-active-insight" class="trend-insight" aria-live="polite">
          <p>{{ insight.summary }}</p><p class="trend-note">适用边界：{{ insight.boundary }}</p>
          <div class="trend-citations"><button v-for="(c, i) in insight.evidence" :key="i" type="button" @click="citation = c">{{ sourceLabel(c) }} <span aria-hidden="true">↗</span></button></div>
        </div>
      </section>
      <div v-else class="trend-empty"><span class="trend-eyebrow">分析尚未生成</span><h3>现有数据已就绪，下一步是比较“题目要求学生做什么”。</h3><p>点击上方“生成分析”查看范围并确认。一次生成后，可反复查看各学期建议。</p><p v-if="years.length < 2">目前不足两个年份。请先在星标管理中补充参照卷。</p></div>
      <section v-if="report" aria-labelledby="trend-comparisons-title">
        <header class="trend-section-heading"><div><span class="trend-eyebrow">考查任务对照</span><h3 id="trend-comparisons-title">同类任务，{{ years.length === 3 ? '三年' : '各年' }}怎么考</h3></div><p>以设问和解题要求比较；点击单元格查看证据。</p></header>
        <div class="trend-table-scroll"><table class="trend-comparison"><thead><tr><th scope="col">观察角度</th><th v-for="year in years" :key="year ?? 0" scope="col">{{ year }}</th></tr></thead>
          <tbody><template v-for="(row, index) in report.analysis.comparisons" :key="index">
            <tr><th scope="row"><span class="trend-kind" :class="`is-${row.kind}`">{{ KIND[row.kind] }}</span><strong>{{ row.title }}</strong></th>
              <td v-for="year in years" :key="year ?? 0"><button v-for="(example, i) in row.examples.filter(e => e.year === year)" :key="i" type="button" @click="citation = example.citation">{{ example.task }}<small>{{ sourceLabel(example.citation) }} ↗</small></button><span v-if="!row.examples.some(e => e.year === year)" class="trend-note">暂无可比依据</span></td></tr>
            <tr class="trend-comparison__observation"><td :colspan="years.length + 1">{{ row.observation }}</td></tr>
          </template></tbody>
        </table></div>
      </section>
      <EntranceTrendDifficulty v-if="papers.length" :statistics="statistics" @evidence="citation = $event" />
      <section v-if="report" class="trend-teaching" aria-labelledby="trend-teaching-title">
        <header class="trend-section-heading"><div><span class="trend-eyebrow">回到课堂</span><h3 id="trend-teaching-title">当前学期，可以怎样教</h3></div><label>教学学期 <select v-model="selectedVolume"><option v-for="v in volumes" :key="v.id" :value="v.id">{{ v.label }}</option></select></label></header>
        <p class="trend-note">建议按所选学期展开；不改变原页面的教学学期。整题涉及后续知识时，只练已具备条件的小问或基础任务。</p>
        <details v-for="(item, index) in teaching" :key="`${selectedVolume}:${index}`" class="trend-teaching__item" :open="index === 0">
          <summary><span class="trend-teaching__number">{{ String(index + 1).padStart(2, '0') }}</span><span><small>{{ chapterName(item.chapter_id) }} · {{ RELATION[item.relation] }}</small><strong>{{ item.focus }}</strong></span></summary>
          <div class="trend-teaching__body"><p>{{ item.action }}</p><p class="trend-note">教学边界：{{ item.boundary }}</p><div class="trend-citations"><button v-for="(c, i) in item.evidence" :key="i" type="button" @click="citation = c">{{ sourceLabel(c) }} ↗</button></div></div>
        </details>
        <p v-if="!teaching.length" class="trend-empty">本次资料未形成该学期有充分依据的建议。可以查看其他学期，或回到原页面查看知识关联。</p>
      </section>
      <details class="trend-sources"><summary>参照来源、资料缺口与分析边界</summary><ul><li v-for="p in papers" :key="p.id">{{ p.title }} · {{ p.year }}<template v-if="p.is_recall"> · 回忆版，需核对题面</template></li></ul>
        <template v-if="report"><p>{{ report.input_scope }} 使用模型：{{ report.model }}。</p><p>资料缺口：{{ report.statistics.gaps.missing_knowledge ?? 0 }} 道题缺直接知识关联；{{ report.statistics.gaps.missing_evidence ?? 0 }} 道题缺解题证据；{{ report.statistics.gaps.missing_difficulty ?? 0 }} 道题缺公式难度。分母为本报告 {{ questionCount }} 道参照题。</p><ul><li v-for="(item, i) in report.analysis.limitations" :key="i">{{ item }}</li></ul></template>
        <p>少量年度试卷只能支持样本内比较，不用于预测下一年命题概率。</p>
      </details>
    </template>
    <EntranceTrendEvidence :citation="citation" :statistics="statistics" @close="citation = null" />
    <AppDialog :open="confirmOpen" title="确认生成中考趋势分析" :dismissible="!submitting" @update:open="confirmOpen = $event">
      <div v-if="preview" class="trend-confirm">
        <p>将分析 {{ preview.years.join('、') }} 年参照卷，共 <strong>{{ preview.question_count }} 道题</strong>。生成所有学期的教学建议，保存后切换学期无需再次生成。</p>
        <dl><dt>内容生成模型</dt><dd>{{ preview.model }}</dd><dt>输入规模</dt><dd>约 {{ preview.input_chars.toLocaleString() }} 字符</dd><dt>本次请求上限</dt><dd>1 次 · 输出最多 {{ preview.output_token_limit.toLocaleString() }} 个 token（模型计量单位）</dd></dl>
        <p>{{ preview.image_scope }}</p><p v-if="preview.missing_knowledge || preview.missing_evidence">本次 {{ preview.question_count }} 道题中，{{ preview.missing_knowledge }} 道缺直接知识关联，{{ preview.missing_evidence }} 道缺解题证据。报告会注明资料边界。</p><p>仅发送题库试题资料，不包含学生身份与作答。</p><p>{{ preview.cost_note }}</p><p class="trend-note">失败或返回依据不足时，保留已有报告，不自动追加请求。新报告通过核对后替换当前显示；原请求资料仍保留在本机。</p>
      </div>
      <template #footer><AppButton :disabled="submitting" @click="confirmOpen = false">暂不生成</AppButton><AppButton variant="primary" :loading="submitting" @click="submit()">确认调用模型</AppButton></template>
    </AppDialog>
  </section>
</template>

<style src="./entrance-trend-report.css"></style>
