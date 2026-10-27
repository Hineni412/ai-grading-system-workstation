<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  getCauseOverview,
  setCauseTheme,
  type CauseOverview,
  type CauseTheme,
  type CauseThemeStudent,
} from '../../api/cause-overview'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'

const props = defineProps<{ sessionId: number | null }>()
const route = useRoute()
const router = useRouter()

const overview = ref<CauseOverview | null>(null)
const loading = ref(false)
const errorText = ref('')
const scope = ref('')
const openTheme = ref<string | null>(null)
const profileStudent = ref<number | null>(null)
const themeEdit = ref<{ reason: string; category: string; theme: string } | null>(null)
const themeEditError = ref('')
const themeEditLoading = ref(false)
let controller: AbortController | null = null

const themes = computed(() => (overview.value?.categories ?? []).flatMap((c) => c.themes))
const themesByKey = computed(() => new Map(themes.value.map((t) => [t.key, t])))
const maxThemeCount = computed(() => Math.max(1, ...themes.value.map((t) => t.student_count)))

const isRepeated = (s: { question_ids: string[]; earlier: unknown[] }) => s.question_ids.length >= 2 || s.earlier.length > 0

// 右栏只列反复的主题；学生按跨场主题数、本场多题主题数排序（后端已排序）。
const rail = computed(() => (overview.value?.repeat_students ?? [])
  .map((s) => ({ ...s, repeated: s.themes.filter(isRepeated) }))
  .filter((s) => s.repeated.length))

const cards = computed(() => {
  const h = overview.value?.highlights
  if (!h) return []
  const list: { label: string; theme: CauseTheme }[] = []
  for (const [label, key] of [['最普遍', h.most_common], ['最多人反复', h.most_repeated], ['跨场仍在犯', h.cross_exam]] as const) {
    const theme = key ? themesByKey.value.get(key) : undefined
    if (theme) list.push({ label, theme })
  }
  return list
})

const profile = computed(() => {
  const sid = profileStudent.value
  if (sid === null) return null
  const items: { theme: CauseTheme; entry: CauseThemeStudent }[] = []
  for (const theme of themes.value) {
    const entry = theme.students.find((s) => s.student_id === sid)
    if (entry) items.push({ theme, entry })
  }
  items.sort((a, b) => Number(isRepeated(b.entry)) - Number(isRepeated(a.entry)) || b.entry.question_ids.length - a.entry.question_ids.length)
  const first = items[0]?.entry
  return { sid, name: first?.student_name ?? `学生 ${sid}`, className: first?.class_name ?? '', items }
})

const themeOptions = computed(() => {
  const edit = themeEdit.value
  if (!edit) return []
  return [...new Set(themes.value.filter((t) => t.category === edit.category).map((t) => t.theme))]
})

async function load(): Promise<void> {
  controller?.abort()
  if (props.sessionId === null) { overview.value = null; return }
  const current = new AbortController()
  controller = current
  loading.value = true
  errorText.value = ''
  try {
    overview.value = await getCauseOverview(props.sessionId, scope.value || null, current.signal)
  } catch (err) {
    if (!current.signal.aborted) errorText.value = err instanceof Error ? err.message : '读取错因分析失败'
  } finally {
    if (controller === current) loading.value = false
  }
}
watch([() => props.sessionId, scope], load, { immediate: true })
onBeforeUnmount(() => controller?.abort())

function questionLink(questionId: string): void {
  void router.push({ query: { ...route.query, tab: 'analysis', question: questionId, ...(scope.value ? { class: scope.value } : {}) } })
}
function openEvidence(studentId: number): void {
  void router.push({ name: 'student-evidence', params: { studentId: String(studentId) } })
}
function classLabel(name: string): string {
  return /^\d+$/.test(name) ? `${name} 班` : name
}
function earlierText(entry: { earlier: { session_name: string; question_ids: string[] }[] }): string {
  return entry.earlier.map((e) => `${e.session_name} ${e.question_ids.join('、')}`).join('；')
}
function openThemeEdit(reason: string, category: string): void {
  themeEdit.value = { reason, category, theme: '' }
  themeEditError.value = ''
}
async function saveThemeEdit(): Promise<void> {
  const edit = themeEdit.value
  if (!edit || props.sessionId === null) return
  const theme = edit.theme.trim()
  if (!theme || theme.length > 20) { themeEditError.value = '主题名需为 1–20 个字'; return }
  themeEditLoading.value = true
  themeEditError.value = ''
  try {
    await setCauseTheme(props.sessionId, edit.reason, theme)
    themeEdit.value = null
    await load()
  } catch (err) {
    themeEditError.value = err instanceof Error ? err.message : '保存失败'
  } finally {
    themeEditLoading.value = false
  }
}
</script>

<template>
  <div class="cause-overview">
    <div class="cause-overview__toolbar">
      <label class="cause-overview__scope">查看范围
        <select v-model="scope" class="app-input">
          <option value="">全部班级</option>
          <option v-for="c in overview?.class_names ?? []" :key="c" :value="c">{{ classLabel(c) }}</option>
        </select>
      </label>
      <span class="cause-overview__warn">含学生姓名，请勿直接外发</span>
    </div>
    <p class="cause-overview__caption">人数为去重学生数；反复＝同一学生同一主题本场 ≥2 题或本学期以前考试也错过，两项可重叠；只含数学与单位错误、过程与表达缺项；不把失分归给错法。</p>
    <StatePanel v-if="loading && !overview" kind="loading" title="正在读取错因分析" />
    <StatePanel v-else-if="errorText" kind="error" title="错因分析暂时无法读取" :description="errorText" retry-label="重新加载" @retry="load" />
    <StatePanel v-else-if="overview && !overview.categories.length" kind="empty" title="本场还没有整理错因" description="点页面顶部「AI 整理」。" />
    <template v-else-if="overview">
      <p v-if="overview.themes_state.unmapped_patterns > 0" class="cause-overview__banner" data-testid="cause-unmapped">
        本场有 {{ overview.themes_state.unmapped_patterns }} 条错法尚未归成主题，暂按原名称显示；点页面顶部「AI 整理」可归类（约 1 次小请求）。
      </p>
      <div class="cause-overview__cards">
        <div v-for="card in cards" :key="card.label" class="cause-card">
          <div class="cause-card__k">{{ card.label }}</div>
          <h3>{{ card.theme.theme }} <span class="badge cat">{{ card.theme.category }}</span></h3>
          <div class="cause-card__n">
            {{ card.label === '跨场仍在犯' ? `以前也错 ${card.theme.earlier_count}` : card.theme.student_count }}<small> 人 / {{ overview.students_with_errors }} 人有错因</small>
          </div>
          <div>
            <span v-for="q in card.theme.questions.slice(0, 4)" :key="q.question_id" class="qchip" role="button" @click="questionLink(q.question_id)">{{ q.question_id }}</span>
            <span v-if="card.theme.questions.length > 4" class="qchip">+{{ card.theme.questions.length - 4 }}</span>
            <span class="badge repeat">反复 {{ card.theme.repeat_count }} 人</span>
          </div>
          <p>代表表现：{{ card.theme.manifestations[0]?.reason ?? card.theme.theme }}</p>
        </div>
      </div>
      <div class="cause-overview__layout">
        <section class="panel cause-overview__main">
          <h2 class="cause-overview__exam">{{ overview.session.name }} · 错因分析</h2>
          <div v-for="cat in overview.categories" :key="cat.category" class="cause-cat">
            <div class="cause-cat__head">{{ cat.category }}
              <small>{{ cat.themes.length }} 主题 · {{ cat.student_count }} 人</small>
              <span class="bar"><i :style="{ width: `${Math.round(cat.student_count / Math.max(1, overview.students_with_errors) * 100)}%` }"></i></span>
            </div>
            <div v-for="t in cat.themes" :key="t.key" class="cause-theme">
              <button type="button" class="cause-theme__top" :aria-expanded="openTheme === t.key" @click="openTheme = openTheme === t.key ? null : t.key">
                <span class="name">{{ openTheme === t.key ? '▾' : '▸' }} {{ t.theme }}</span>
                <span class="badge cat">{{ t.student_count }} 人</span>
                <span class="bar"><i :style="{ width: `${Math.round(t.student_count / maxThemeCount * 100)}%` }"></i></span>
                <span v-if="t.repeat_count" class="badge repeat">反复 {{ t.repeat_count }} 人</span>
                <span v-if="t.earlier_count" class="badge cross">以前考试也出现</span>
                <span class="meta"><span v-for="q in t.questions" :key="q.question_id" class="qchip" role="button" @click.stop="questionLink(q.question_id)">{{ q.question_id }}</span></span>
              </button>
              <div v-if="openTheme === t.key" class="cause-theme__detail">
                <p class="cause-overview__note">
                  反复 {{ t.repeat_count }} 人（本场多题 {{ t.within_count }} · 以前也错 {{ t.earlier_count }}，可重叠）<template v-if="t.earlier_only_count">；另有 {{ t.earlier_only_count }} 人以前错过、本场未再错</template>
                </p>
                <div v-for="m in t.manifestations" :key="m.reason" class="cause-mani">
                  <span><b>表现</b> {{ m.reason }}</span>
                  <small>{{ m.questions.map(q => `${q.question_id} · ${q.count} 人`).join('，') }}</small>
                  <AppButton type="button" variant="ghost" size="small" @click="openThemeEdit(m.reason, t.category)">改主题</AppButton>
                </div>
                <div class="cause-overview__note">学生（反复的在前）</div>
                <div class="stu-line">
                  <button
                    v-for="s in [...t.students].sort((a, b) => Number(isRepeated(b)) - Number(isRepeated(a)))"
                    :key="s.student_id" type="button" class="s" :class="{ rp: s.question_ids.length >= 2, xr: s.earlier.length }"
                    @click="profileStudent = s.student_id"
                  >
                    {{ s.student_name }}
                    <span v-if="s.question_ids.length >= 2" class="badge repeat">本场 {{ s.question_ids.length }} 题</span>
                    <span v-for="e in s.earlier" :key="e.session_id" class="badge cross">{{ e.session_name }}也错</span>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </section>
        <aside class="panel cause-overview__rail">
          <h3>反复犯错的学生（{{ rail.length }} 人）</h3>
          <p class="cause-overview__note">同一主题在本场 ≥2 题出现，或以前考试也错过；●＝以前考试也错过。</p>
          <button v-for="r in rail" :key="r.student_id" type="button" class="stu" @click="profileStudent = r.student_id">
            <b>{{ r.student_name }}</b><small> · {{ classLabel(r.class_name) }} · {{ r.repeated.length }} 个主题反复{{ r.cross_count ? `（${r.cross_count} 个跨场）` : '' }}</small>
            <span class="th"><span v-for="t in r.repeated" :key="t.key">{{ t.theme }}{{ t.earlier.length ? ' ●' : '' }}</span></span>
          </button>
        </aside>
      </div>
    </template>

    <div v-if="profile" class="cause-profile" role="dialog" aria-label="学生错因档案">
      <div class="cause-profile__head">
        <b>{{ profile.name }}</b><small>{{ classLabel(profile.className) }}</small>
        <AppButton type="button" variant="ghost" size="small" @click="openEvidence(profile.sid)">查看作答证据</AppButton>
        <AppButton type="button" variant="ghost" size="small" @click="profileStudent = null">关闭</AppButton>
      </div>
      <p class="cause-overview__note">本场涉及 {{ profile.items.length }} 个主题，其中反复 {{ profile.items.filter(x => isRepeated(x.entry)).length }} 个。</p>
      <div v-for="x in profile.items" :key="x.theme.key" class="qline">
        <b>{{ x.theme.theme }}</b><span class="badge cat">{{ x.theme.category }}</span>
        <span v-if="x.entry.question_ids.length >= 2" class="badge repeat">本场 {{ x.entry.question_ids.length }} 题</span>
        <span v-if="x.entry.earlier.length" class="badge cross">以前也错</span>
        <small>本场：{{ x.entry.question_ids.join('、') }}<template v-if="x.entry.earlier.length">；以前：{{ earlierText(x.entry) }}</template></small>
      </div>
      <p v-if="!profile.items.length" class="cause-overview__note">该生本场没有归类的错因。</p>
    </div>

    <div v-if="themeEdit" class="cause-profile" role="dialog" aria-label="改主题">
      <div class="cause-profile__head"><b>改主题：{{ themeEdit.reason }}</b>
        <AppButton type="button" variant="ghost" size="small" @click="themeEdit = null">关闭</AppButton></div>
      <select v-model="themeEdit.theme" class="app-input">
        <option value="">选择同一大类的已有主题…</option>
        <option v-for="t in themeOptions" :key="t" :value="t">{{ t }}</option>
      </select>
      <input v-model="themeEdit.theme" class="app-input" placeholder="或输入新主题名（1–20 字）">
      <p v-if="themeEditError" class="cause-overview__error" role="alert">{{ themeEditError }}</p>
      <AppButton variant="primary" :loading="themeEditLoading" @click="saveThemeEdit">保存</AppButton>
    </div>
  </div>
</template>

<style src="../../styles/cause-analysis.css" scoped></style>
