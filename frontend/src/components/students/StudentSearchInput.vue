<script setup lang="ts" generic="Id extends string | number">
import { Popup } from 'tdesign-vue-next'
import { computed, nextTick, ref, useId } from 'vue'
import { attachControlPopup, controlPopupProps } from '../../lib/utils'
import { formatClassName } from '../../utils/class-label'
import { matchesStudentText, studentSearchLimit, type StudentSearchFilter, type StudentSearchOption } from '../../utils/student-search'

const props = defineProps<{
  students: readonly StudentSearchOption<Id>[]
  label: string
  placeholder?: string
  inputId?: string
  testId?: string
  loading?: boolean
}>()
const filter = defineModel<StudentSearchFilter<Id>>({ required: true })
const listId = useId()
const focused = ref(false)
const dismissed = ref(false)
const activeId = ref<Id | null>(null)
const open = computed(() => focused.value && !dismissed.value && filter.value.studentId === null && !!filter.value.text.trim())
const candidates = computed(() => open.value
  ? props.students.filter(student => matchesStudentText(student, filter.value.text)).slice(0, studentSearchLimit)
  : [])
const active = computed(() => candidates.value.find(student => student.student_id === activeId.value))
const optionId = (student: StudentSearchOption<Id>) => listId + '-' + student.student_id
const text = computed({
  get: () => filter.value.text,
  set: (value: string) => {
    dismissed.value = false
    activeId.value = null
    filter.value = { text: value, studentId: null }
  },
})

function close(): void {
  dismissed.value = true
  activeId.value = null
}
function choose(student: StudentSearchOption<Id>): void {
  filter.value = { text: student.student_name, studentId: student.student_id }
  close()
}
function keydown(event: KeyboardEvent): void {
  if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return
  if (dismissed.value && filter.value.studentId === null && filter.value.text.trim()
    && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) dismissed.value = false
  if (event.key === 'Enter') {
    event.preventDefault()
    event.stopPropagation()
    const student = active.value ?? candidates.value[0]
    if (student) choose(student)
    return
  }
  if (!open.value) return
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    close()
    return
  }
  if (!candidates.value.length || (event.key !== 'ArrowDown' && event.key !== 'ArrowUp')) return
  event.preventDefault()
  const current = candidates.value.findIndex(student => student.student_id === activeId.value)
  const last = candidates.value.length - 1
  const index = event.key === 'ArrowDown' ? (current >= last ? 0 : current + 1) : (current <= 0 ? last : current - 1)
  const student = candidates.value[index]!
  activeId.value = student.student_id
  void nextTick(() => document.getElementById(optionId(student))?.scrollIntoView?.({ block: 'nearest' }))
}
</script>

<template>
  <div class="student-search-input">
    <Popup :visible="open" :attach="attachControlPopup" v-bind="controlPopupProps"
      placement="bottom-left" overlay-class-name="t-select__dropdown" overlay-inner-class-name="t-select__dropdown-inner">
      <div class="student-search-input__trigger">
        <slot name="prefix" />
        <input :id="inputId" v-model="text" class="app-input" type="search" role="combobox"
          :aria-label="label" :placeholder="placeholder ?? '姓名、学号、班级或拼音'" :data-testid="testId"
          autocomplete="off" aria-autocomplete="list" :aria-expanded="open" :aria-controls="open ? listId : undefined"
          :aria-activedescendant="active ? optionId(active) : undefined"
          @focus="focused = true; dismissed = false" @blur="focused = false; close()" @keydown="keydown">
      </div>
      <template #content>
        <ul :id="listId" class="t-select__list" role="listbox" :aria-label="label">
          <li v-for="student in candidates" :id="optionId(student)" :key="student.student_id"
            class="t-select-option t-size-m" :class="{ 't-select-option--hover': active === student }"
            role="option" :aria-selected="active === student"
            @mousedown.prevent @click="choose(student)">
            <div class="student-search-input__option">
              <strong>{{ student.student_name }}</strong>
              <span>{{ [student.student_code, formatClassName(student.class_name)].filter(Boolean).join(' · ') }}</span>
            </div>
          </li>
        </ul>
        <div v-if="!candidates.length" class="t-select__empty" role="status">
          {{ loading ? '正在读取学生名单…' : '没有匹配的学生' }}
        </div>
      </template>
    </Popup>
  </div>
</template>

<style scoped>
.student-search-input { min-width: 0; }
.student-search-input__trigger { position: relative; width: 100%; }
.student-search-input__trigger input { width: 100%; font-size: inherit; }
.student-search-input__option { display: grid; min-width: 0; overflow-wrap: anywhere; white-space: normal; }
.student-search-input__option > span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
</style>
