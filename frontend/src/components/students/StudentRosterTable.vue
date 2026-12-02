<script setup lang="ts">
import { vContentChange } from '../../lib/utils'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import StatePanel from '../design-system/StatePanel.vue'
import { useStudentRosterStore } from '../../stores/students'
import { fetchStudents, type StudentSummary } from '../../api/students'
import { normalizeStudentSearch, rosterSearchOption, type StudentSearchFilter } from '../../utils/student-search'
import StudentImportDesk from './StudentImportDesk.vue'
import StudentSearchInput from './StudentSearchInput.vue'

const roster = useStudentRosterStore()
const search = computed<StudentSearchFilter>({
  get: () => ({ text: roster.search, studentId: roster.searchStudentId }),
  set: ({ text, studentId }) => {
    roster.search = text
    roster.searchStudentId = studentId
  },
})
const rosterOptions = ref<StudentSummary[]>([])
const loadingOptions = ref(false)
const candidates = computed(() => rosterOptions.value
  .filter(student => !roster.className || student.class_name === roster.className).map(rosterSearchOption))
watch([() => !!roster.search.trim(), () => roster.workspace?.roster_revision], async ([searching], _, onCleanup) => {
  if (!searching) {
    rosterOptions.value = []
    loadingOptions.value = false
    return
  }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  loadingOptions.value = true
  try {
    const students = await fetchStudents(controller.signal)
    if (!controller.signal.aborted) rosterOptions.value = students
  } catch {
    if (!controller.signal.aborted) rosterOptions.value = []
  } finally {
    if (!controller.signal.aborted) loadingOptions.value = false
  }
}, { immediate: true })
let timer: ReturnType<typeof setTimeout> | undefined
function applyFilters() { void roster.load({ page: 1 }) }
watch([() => roster.search, () => roster.searchStudentId], ([, studentId]) => {
  clearTimeout(timer)
  if (studentId === null) timer = setTimeout(applyFilters, 300)
  else applyFilters()
})
watch(() => roster.className, () => { clearTimeout(timer); applyFilters() })
onBeforeUnmount(() => clearTimeout(timer))
function clearFilters() { search.value = { text: '', studentId: null }; roster.className = '' }

interface StudentGroup { name: string; label: string; students: StudentSummary[] }
const groups = computed<StudentGroup[]>(() => {
  const byClass = new Map<string, StudentSummary[]>()
  for (const student of roster.workspace?.items ?? []) {
    const key = student.class_name ?? ''
    const list = byClass.get(key) ?? []
    list.push(student)
    byClass.set(key, list)
  }
  const names = [...byClass.keys()].filter(name => name !== '')
    .sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true }))
  if (byClass.has('')) names.push('')
  return names.map(name => ({
    name,
    label: classLabel(name),
    students: (byClass.get(name) ?? []).slice()
      .sort((a, b) => a.student_code.localeCompare(b.student_code, 'zh-CN', { numeric: true })),
  }))
})
const showCounts = computed(() => (roster.workspace?.total_pages ?? 1) <= 1)

function highlightParts(text: string): Array<{ value: string; hit: boolean }> {
  const needle = normalizeStudentSearch(roster.search)
  if (!needle) return [{ value: text, hit: false }]
  const parts: Array<{ value: string; hit: boolean }> = []
  const lower = text.toLocaleLowerCase('zh-CN')
  let index = 0
  for (;;) {
    const found = lower.indexOf(needle, index)
    if (found < 0) {
      parts.push({ value: text.slice(index), hit: false })
      break
    }
    if (found > index) parts.push({ value: text.slice(index, found), hit: false })
    parts.push({ value: text.slice(found, found + needle.length), hit: true })
    index = found + needle.length
  }
  return parts.filter(part => part.value !== '')
}
</script>
<template>
  <section class="settings-panel student-ledger" aria-label="当前学生">
    <div class="student-ledger__toolbar">
      <StudentSearchInput v-model="search" class="student-ledger__search" label="搜索学生" :students="candidates" :loading="loadingOptions" />
      <AppClassFilter :model-value="roster.className" :classes="roster.workspace?.class_names ?? []"
        all-value="" aria-label="筛选班级" @update:model-value="roster.className = $event ?? ''" />
      <span class="settings-note">共 {{ roster.workspace?.total ?? 0 }} 名</span>
      <StudentImportDesk />
    </div>
    <StatePanel v-if="roster.loadState === 'loading' && !roster.workspace" kind="loading" title="正在读取学生名单…" />
    <StatePanel v-else-if="roster.loadState === 'error'" kind="error" title="学生名单暂时无法读取" :description="roster.errorMessage" retry-label="重新加载" @retry="roster.load()" />
    <StatePanel v-else-if="roster.workspace?.total === 0" kind="empty" compact title="没有符合条件的学生">
      <template #actions><AppButton variant="ghost" @click="clearFilters">清除筛选</AppButton></template>
    </StatePanel>
    <div v-else v-content-change="roster.workspace?.page" class="student-ledger__groups" data-testid="student-roster-table" aria-label="学生名单">
      <section v-for="group in groups" :key="group.name || 'unassigned'" class="student-ledger__group">
        <h3 class="student-ledger__group-title">{{ group.label }}<template v-if="showCounts"> · {{ group.students.length }} 人</template></h3>
        <div class="student-ledger__columns">
          <button
            v-for="student in group.students"
            :key="student.id"
            type="button"
            class="student-ledger__entry"
            :data-student-id="student.id"
            :aria-label="`编辑 ${student.name}`"
            @click="roster.selectStudent(student.id)"
          >
            <span class="student-ledger__code"><template v-for="(part, i) in highlightParts(student.student_code)" :key="i"><mark v-if="part.hit">{{ part.value }}</mark><template v-else>{{ part.value }}</template></template></span>
            <strong class="student-ledger__name app-action-label"><template v-for="(part, i) in highlightParts(student.name)" :key="i"><mark v-if="part.hit">{{ part.value }}</mark><template v-else>{{ part.value }}</template></template></strong>
            <svg class="student-ledger__edit-icon" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 3a2.85 2.85 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" /><path d="m15 5 4 4" /></svg>
          </button>
        </div>
      </section>
    </div>
    <div v-if="roster.workspace && roster.workspace.total_pages > 1" class="student-pagination">
      <AppButton variant="secondary" :disabled="roster.workspace.page <= 1" @click="roster.load({ page: roster.workspace.page - 1 })">上一页</AppButton>
      <span>第 {{ roster.workspace.page }} / {{ roster.workspace.total_pages }} 页</span>
      <AppButton variant="secondary" :disabled="roster.workspace.page >= roster.workspace.total_pages" @click="roster.load({ page: roster.workspace.page + 1 })">下一页</AppButton>
    </div>
  </section>
</template>
