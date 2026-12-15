<script setup lang="ts">
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import { vContentChange } from '../../lib/utils'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Pencil } from '@lucide/vue'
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
const optionsFailed = ref(false)
const optionsRetry = ref(0)
const candidates = computed(() => rosterOptions.value
  .filter(student => !roster.className || student.class_name === roster.className).map(rosterSearchOption))
watch([() => !!roster.search.trim(), () => roster.workspace?.roster_revision, optionsRetry], async ([searching], _, onCleanup) => {
  optionsFailed.value = false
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
    if (!controller.signal.aborted) {
      rosterOptions.value = []
      optionsFailed.value = true
    }
  } finally {
    if (!controller.signal.aborted) loadingOptions.value = false
  }
}, { immediate: true })
const ledger = ref<HTMLElement>()
const groupsElement = ref<HTMLElement>()
const position = defineModel<{ top: number; active?: number }>('position')
const activeId = ref(position.value?.active)
onMounted(() => {
  if (position.value && groupsElement.value) groupsElement.value.scrollTop = position.value.top
})
const typing = ref(false)
const updating = computed(() => typing.value || roster.loadState === 'loading')
const filtered = computed(() => !!(roster.search || roster.className || roster.searchStudentId))
const previousFilters = ref<{ search: StudentSearchFilter; className: string }>()
let timer: ReturnType<typeof setTimeout> | undefined
let restoring = false
function applyFilters() {
  typing.value = false
  void roster.load({ page: 1 })
}
watch([() => roster.search, () => roster.searchStudentId, () => roster.className],
  ([text, studentId, group], [, , previousGroup]) => {
    clearTimeout(timer)
    if (!restoring) previousFilters.value = undefined
    const immediate = restoring || studentId !== null || !text || group !== previousGroup
    restoring = false
    if (immediate) applyFilters()
    else {
      typing.value = true
      timer = setTimeout(applyFilters, 300)
    }
  })
onBeforeUnmount(() => {
  clearTimeout(timer)
  position.value = { top: groupsElement.value?.scrollTop ?? 0, active: activeId.value }
})
function toggleFilters() {
  const previous = previousFilters.value
  previousFilters.value = previous ? undefined : { search: search.value, className: roster.className }
  restoring = true
  search.value = previous?.search ?? { text: '', studentId: null }
  roster.className = previous?.className ?? ''
}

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

const orderedIds = computed(() => groups.value.flatMap(group => group.students.map(student => student.id)))
const focusId = computed(() => activeId.value && orderedIds.value.includes(activeId.value) ? activeId.value : orderedIds.value[0])
let openedIndex = 0
const returning = ref(false)
function editStudent(id: number) {
  activeId.value = id
  openedIndex = orderedIds.value.indexOf(id)
  roster.selectStudent(id)
}
function restoreFocus() {
  returning.value = true
}
defineExpose({ restoreFocus })

// 保存或删除之后名单还在重读，原按钮可能暂时禁用，或已随学生移除。
watch([returning, updating], ([restore, loading]) => {
  if (!restore || loading) return
  returning.value = false
  if (document.activeElement !== document.body && !document.activeElement?.closest('.student-edit-dialog')) return
  const id = activeId.value && orderedIds.value.includes(activeId.value)
    ? activeId.value : orderedIds.value[Math.min(openedIndex, orderedIds.value.length - 1)]
  const target = groupsElement.value?.querySelector<HTMLButtonElement>(`[data-student-id="${id}"]`)
    ?? ledger.value?.querySelector<HTMLInputElement>('.student-ledger__search input')
  target?.focus()
}, { flush: 'post' })

function adjacentColumn(target: HTMLButtonElement, direction: number) {
  const current = target.getBoundingClientRect()
  const entries = target.parentElement?.querySelectorAll<HTMLButtonElement>('[data-student-id]') ?? []
  let best = Infinity
  let closest: HTMLButtonElement | undefined
  for (const entry of entries) {
    const rect = entry.getBoundingClientRect()
    const dx = (rect.left - current.left) * direction
    if (dx < current.width / 2) continue
    const distance = Math.hypot(dx, rect.top - current.top)
    if (distance < best) { closest = entry; best = distance }
  }
  closest?.focus()
}
function navigateRoster(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return
  const target = event.target as HTMLButtonElement
  const index = orderedIds.value.indexOf(Number(target.dataset.studentId))
  if (index < 0) return
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault()
    adjacentColumn(target, event.key === 'ArrowRight' ? 1 : -1)
    return
  }
  const destination: Record<string, number> = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: orderedIds.value.length - 1 }
  const next = destination[event.key]
  if (next === undefined) return
  event.preventDefault()
  const id = orderedIds.value[next]
  if (id !== undefined) groupsElement.value?.querySelector<HTMLButtonElement>(`[data-student-id="${id}"]`)?.focus()
}
watch(() => roster.workspace, async (current, last) => {
  if (!current || !last) return
  if (current.page !== last.page) {
    activeId.value = undefined
    await nextTick()
    if (groupsElement.value) groupsElement.value.scrollTop = 0
  }
})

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
  <section ref="ledger" class="settings-panel student-ledger" aria-label="当前学生">
    <div class="student-ledger__toolbar">
      <StudentSearchInput v-model="search" class="student-ledger__search" label="搜索学生" :students="candidates" :loading="loadingOptions" />
      <AppClassFilter :model-value="roster.className" :classes="roster.workspace?.class_names ?? []"
        all-value="" aria-label="筛选班级" @update:model-value="roster.className = $event ?? ''" />
      <span v-if="roster.workspace && roster.loadState !== 'error'" role="status" class="settings-note">{{ updating ? '正在更新…' : `共 ${roster.workspace.total} 名` }}</span>
      <AppButton v-if="filtered || previousFilters" variant="ghost" size="small" @click="toggleFilters">{{ previousFilters ? '恢复筛选' : '清除筛选' }}</AppButton>
      <FeedbackBanner v-if="roster.errorMessage && roster.loadState !== 'error' && !roster.selectedStudent && roster.importState === 'idle'" role="alert" tone="error" :description="roster.errorMessage" />
      <FeedbackBanner v-if="roster.noticeMessage" role="status" tone="success" dismissible @dismiss="roster.noticeMessage = ''" :description="roster.noticeMessage" />
      <StatePanel v-if="optionsFailed" compact kind="error" title="候选名单读取失败" description="仍可按姓名、学号或班级检索。" retry-label="重新读取候选" @retry="optionsRetry++" />
      <StudentImportDesk />
    </div>
    <StatePanel v-if="roster.loadState === 'loading' && !roster.workspace" kind="loading" title="正在读取学生名单…" />
    <StatePanel v-else-if="roster.loadState === 'error'" kind="error" title="学生名单暂时无法读取" :description="roster.errorMessage" retry-label="重新加载" @retry="roster.load()" />
    <StatePanel v-else-if="roster.workspace?.total === 0" kind="empty"
      :title="updating ? '正在更新名单…' : filtered ? '没有符合条件的学生' : '还没有学生'"
      :description="updating ? undefined : filtered ? '可以更换班级或清除筛选。' : '从右上角导入 CSV 或 Excel 名单，核对后再写入。'" />
    <div v-else ref="groupsElement" v-content-change="roster.workspace?.page" class="student-ledger__groups"
      data-testid="student-roster-table" aria-label="学生名单" :aria-busy="updating" @keydown="navigateRoster">
      <section v-for="group in groups" :key="group.name || 'unassigned'" class="student-ledger__group">
        <h3 class="student-ledger__group-title">{{ group.label }}<template v-if="showCounts"> · {{ group.students.length }} 人</template></h3>
        <div class="student-ledger__columns">
          <button
            v-for="student in group.students"
            :key="student.id"
            type="button"
            class="student-ledger__entry"
            :data-student-id="student.id"
            :aria-label="`编辑 ${student.name}，${student.student_code}，${group.label}`"
            :tabindex="focusId === student.id ? 0 : -1" :disabled="updating"
            @focus="activeId = student.id"
            @click="editStudent(student.id)"
          >
            <span class="student-ledger__code"><template v-for="(part, i) in highlightParts(student.student_code)" :key="i"><mark v-if="part.hit">{{ part.value }}</mark><template v-else>{{ part.value }}</template></template></span>
            <strong class="student-ledger__name app-action-label"><template v-for="(part, i) in highlightParts(student.name)" :key="i"><mark v-if="part.hit">{{ part.value }}</mark><template v-else>{{ part.value }}</template></template></strong>
            <Pencil class="student-ledger__edit-icon" :size="13" aria-hidden="true" />
          </button>
        </div>
      </section>
    </div>
    <div v-if="roster.loadState !== 'error' && roster.workspace && roster.workspace.total_pages > 1" class="student-pagination">
      <AppButton variant="secondary" :disabled="updating || roster.workspace.page <= 1" @click="roster.load({ page: roster.workspace.page - 1 })">上一页</AppButton>
      <span>第 {{ roster.workspace.page }} / {{ roster.workspace.total_pages }} 页</span>
      <AppButton variant="secondary" :disabled="updating || roster.workspace.page >= roster.workspace.total_pages" @click="roster.load({ page: roster.workspace.page + 1 })">下一页</AppButton>
    </div>
  </section>
</template>
