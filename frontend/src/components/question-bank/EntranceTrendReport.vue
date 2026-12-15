<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, onMounted, ref, watch } from 'vue'
import { ChevronDown, ArrowUpRight } from '@lucide/vue'
import type { EntranceProfileReport } from '../../api/question-bank'
import type { TrendCitation, TrendInsight, TrendStatistics } from '../../api/entrance-trends'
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
const activeInsight = ref<TrendInsight | null>(null)
const citation = ref<TrendCitation | null>(null)
const titleElement = ref<HTMLElement | null>(null)
onMounted(() => titleElement.value?.focus({ preventScroll: true }))
const KIND = { stable: '持续出现', changed: '观察到变化', uncertain: '仍需核对' }
const RELATION = { direct: '本学期可练', prerequisite: '为后续打基础', review: '联系旧知识' }
const forms = ['选择', '填空', '解答']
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
const firstPaper = computed(() => papers.value[0])
const years = computed(() => papers.value.map(p => p.year))
const questionCount = computed(() => new Set(statistics.value.occurrences.map(r => r.question_id)).size)
const recallYears = computed(() => papers.value.filter(p => p.is_recall).map(p => p.year).join('、'))
const changes = computed(() => report.value?.analysis.insights.filter(i => i.kind !== 'stable') ?? [])
const stable = computed(() => report.value?.analysis.insights.filter(i => i.kind === 'stable') ?? [])
const volumes = computed(() => report.value?.statistics.curriculum ?? [])
watch(volumes, values => {
  if (values.length && !values.some(v => v.id === selectedVolume.value)) selectedVolume.value = values[0]!.id
}, { immediate: true })
const volume = computed(() => volumes.value.find(v => v.id === selectedVolume.value))
const teaching = computed(() => report.value?.analysis.teaching.filter(t => t.volume_id === selectedVolume.value) ?? [])
const createdAt = computed(() => report.value ? new Date(report.value.created_at).toLocaleString('zh-CN', { hour12: false }) : '')
const structureState = computed(() => {
  if (papers.value.length < 2) return 'unknown'
  const signatures = papers.value.map(p => {
    const structure = statistics.value.structure[String(p.id)]
    if (!structure || forms.some(f => !Number.isFinite(structure[f]?.count) || !Number.isFinite(structure[f]?.points))) return null
    return JSON.stringify([p.question_count, p.total_points, ...forms.map(f => [structure[f]!.count, structure[f]!.points])])
  })
  if (signatures.some(s => s === null)) return 'unknown'
  return new Set(signatures).size === 1 ? 'same' : 'changed'
})
const activeComparison = computed(() => {
  const insight = activeInsight.value
  if (!insight || !report.value) return null
  const ids = new Set(insight.evidence.map(c => c.question_id))
  const candidates = report.value.analysis.comparisons.map(row => ({ row,
    matches: new Set(row.examples.filter(e => ids.has(e.citation.question_id)).map(e => e.citation.question_id)).size,
  })).filter(c => c.matches > 0)
  candidates.sort((a, b) => b.matches - a.matches || Number(b.row.kind === insight.kind) - Number(a.row.kind === insight.kind))
  return candidates[0]?.row ?? null
})
function firstSentence(text: string) {
  const end = text.search(/[。！？]/u)
  return end < 0 ? text : text.slice(0, end + 1)
}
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
function closeEvidence() { citation.value = null; activeInsight.value = null }
watch(() => report.value?.id, closeEvidence)
</script>

<template>
  <section class="entrance-trend-report" aria-labelledby="entrance-trend-report-title">
    <nav class="trend-toolbar" aria-label="报告操作">
      <BackButton label="中考考情" @click="emit('close')" />
      <div v-if="error" class="trend-message trend-message--error app-notice" role="alert">{{ error }} <AppButton v-if="!workspace" size="small" @click="load">重新读取</AppButton></div>
      <div v-if="running" class="trend-message app-notice" role="status"><strong>正在生成补充报告</strong><span>{{ job?.detail || '任务在后台运行，可以返回原页面继续工作。' }}</span></div>
      <div v-else-if="failure" class="trend-message trend-message--warning app-notice" role="status">{{ failure }}</div>
      <div v-if="workspace?.stale" class="trend-message trend-message--warning app-notice" role="status">题库资料已更新。下方保留上次报告与统计，点击“更新分析”可重新确认生成范围。</div>
      <AppButton v-if="pendingRequest" :loading="submitting" @click="submit(true)">继续原请求</AppButton>
      <AppButton v-else variant="secondary" :loading="preparing"
        :disabled="loading || running || years.length < 2" @click="prepare">{{ report ? '更新分析' : '生成分析' }}</AppButton>
    </nav>
    <header class="trend-intro">
      <h2 id="entrance-trend-report-title" ref="titleElement" tabindex="-1">{{ years.length === 3 ? '三年' : '近年' }}中考变化，如何落到教学</h2>
      <p v-if="years.length" class="trend-source-line" :title="createdAt ? `保存于 ${createdAt}` : undefined">{{ years.join('—') }} · 深圳数学 · {{ papers.length }} 套参照卷 · {{ questionCount }} 道题 <span v-if="recallYears" class="trend-recall">{{ recallYears }} 为回忆版</span><span>仅 {{ years.length }} 年样本</span></p>
    </header>
    <StatePanel v-if="loading && !workspace" kind="loading" title="正在读取已保存的报告" />
    <template v-else-if="workspace || !error">
      <p v-if="structureState === 'same' && firstPaper" class="trend-structure-note"><strong>{{ years.length }} 年结构一致：{{ firstPaper.question_count }} 题 · {{ firstPaper.total_points }} 分</strong><span v-for="form in forms" :key="form">{{ form }} {{ statistics.structure[String(firstPaper.id)]?.[form]?.count }} 题 / {{ statistics.structure[String(firstPaper.id)]?.[form]?.points }} 分</span></p>
      <section v-else-if="structureState === 'changed'" class="trend-structure-section" aria-label="题目结构变化">
        <header class="trend-section-heading"><h3>题目结构有变化</h3><p>对照各年的题量与分值</p></header>
        <div class="trend-structure"><div v-for="p in papers" :key="p.id" class="trend-structure__year">
          <div><strong>{{ p.year }}</strong><span>{{ p.question_count }} 题 · {{ p.total_points }} 分<small v-if="p.is_recall"> · 回忆版</small></span></div>
          <div class="trend-structure__bar" aria-hidden="true"><span v-for="(form, index) in forms" :key="form" :class="`form-${index}`" :style="{ width: share(p.id, form) }" /></div>
          <p><span v-for="form in forms" :key="form">{{ form }} {{ statistics.structure[String(p.id)]?.[form]?.count }} 题 / {{ statistics.structure[String(p.id)]?.[form]?.points }} 分</span></p>
        </div></div>
      </section>
      <p v-else-if="papers.length" class="trend-note">题目结构资料尚未齐全，暂不判断变化。</p>
      <template v-if="report">
        <section class="trend-findings" aria-labelledby="trend-findings-title">
          <header class="trend-section-heading"><h3 id="trend-findings-title">值得关注的变化</h3><p>点击查看三年依据</p></header>
          <div v-if="changes.length" class="trend-change-grid"><article v-for="(item, index) in changes" :key="index" class="trend-change" :class="{ 'is-active': activeInsight === item }">
            <h4>{{ item.title }}</h4><span v-if="item.kind === 'uncertain'" class="trend-kind is-uncertain">仍需核对</span>
            <p v-if="firstSentence(item.summary).length <= 70">{{ firstSentence(item.summary) }}</p>
            <AppButton variant="preview" size="small" type="button" aria-haspopup="dialog" :aria-label="`${item.title}：查看三年依据`" @click="activeInsight = item">三年依据</AppButton>
          </article></div>
          <p v-else class="trend-note">本次资料未形成有充分依据的变化结论，可展开查看持续要求。</p>
        </section>
        <details v-if="stable.length" class="trend-stable"><summary><strong>持续要求</strong><span>{{ stable.length }} 项，展开查看</span><ChevronDown :size="14" aria-hidden="true" /></summary>
          <article v-for="(item, index) in stable" :key="index" class="trend-stable__item"><h4>{{ item.title }}</h4><p>{{ item.summary }}</p><p class="trend-note">适用边界：{{ item.boundary }}</p><div class="trend-citations"><button class="app-text-action" v-for="(c, i) in item.evidence" :key="i" type="button" @click="citation = c">{{ sourceLabel(c) }} <ArrowUpRight :size="14" aria-hidden="true" /></button></div></article>
        </details>
        <section class="trend-teaching" aria-labelledby="trend-teaching-title">
          <header class="trend-section-heading"><h3 id="trend-teaching-title">本学期怎么教</h3><label>教学学期 <TSelect v-select-input class="app-select" v-model="selectedVolume"><TOption v-for="v in volumes" :key="v.id" :value="v.id" :label="(v.label)" /></TSelect></label></header>
          <div class="trend-teaching-grid"><details v-for="(item, index) in teaching" :key="`${selectedVolume}:${index}`" class="trend-teaching__item">
            <summary><small>{{ chapterName(item.chapter_id) }}<template v-if="item.relation !== 'direct'"> · {{ RELATION[item.relation] }}</template></small><strong>{{ item.focus }}</strong><p>{{ firstSentence(item.action) }}</p><span class="trend-reveal">依据与边界 <ChevronDown :size="13" aria-hidden="true" /></span></summary>
            <div class="trend-teaching__body"><p><strong>完整任务：</strong>{{ item.action }}</p><p class="trend-note"><strong>适用边界：</strong>{{ item.boundary }}</p><div class="trend-citations"><button class="app-text-action" v-for="(c, i) in item.evidence" :key="i" type="button" @click="citation = c">{{ sourceLabel(c) }} <ArrowUpRight :size="14" aria-hidden="true" /></button></div></div>
          </details></div>
          <p v-if="!teaching.length" class="trend-note">本次资料未形成该学期有充分依据的建议，可以切换学期查看。</p>
        </section>
      </template>
      <StatePanel v-else-if="years.length < 2" kind="empty" title="趋势分析至少需要两个年份" description="请在试卷目录中星标不同年份的深圳中考真题卷，并核对年份。">
        <template #actions><AppButton variant="secondary" :as="RouterLink" :to="{ query: { tab: 'paper' } }">去试卷目录</AppButton></template>
      </StatePanel>
      <div v-else-if="!running && !pendingRequest" class="trend-empty"><h3>可以生成教学建议</h3><p>点击“生成分析”查看范围和费用，确认后才调用模型。已保存的报告可反复查看。</p></div>
      <EntranceTrendDifficulty v-if="papers.length" :statistics="statistics" @evidence="citation = $event" />
      <details v-if="report" class="trend-comparisons"><summary><strong>三年完整对照</strong><span>{{ report.analysis.comparisons.length }} 类考查任务</span><ChevronDown :size="14" aria-hidden="true" /></summary>
        <div class="trend-table-scroll"><table class="trend-comparison"><thead><tr><th scope="col">考查任务</th><th v-for="year in years" :key="year ?? 0" scope="col">{{ year }}</th></tr></thead><tbody><template v-for="(row, index) in report.analysis.comparisons" :key="index">
          <tr><th scope="row"><span class="trend-kind" :class="`is-${row.kind}`">{{ KIND[row.kind] }}</span><strong>{{ row.title }}</strong></th><td v-for="year in years" :key="year ?? 0"><button class="app-text-action" v-for="(example, i) in row.examples.filter(e => e.year === year)" :key="i" type="button" @click="citation = example.citation">{{ example.task }}<small>{{ sourceLabel(example.citation) }} ↗</small></button><span v-if="!row.examples.some(e => e.year === year)" class="trend-note">暂无可比依据</span></td></tr>
          <tr class="trend-comparison__observation"><td :colspan="years.length + 1">{{ row.observation }}</td></tr>
        </template></tbody></table></div>
      </details>
    </template>
    <EntranceTrendEvidence :citation="citation" :insight="activeInsight" :comparison="activeComparison" :statistics="statistics" @close="closeEvidence" @back="citation = null" @citation="citation = $event" />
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
