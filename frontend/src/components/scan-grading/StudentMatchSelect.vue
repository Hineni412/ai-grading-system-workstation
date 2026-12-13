<script setup lang="ts">
import { Option as TOption, type SelectOption, type SelectValue } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, ref, useId, watch } from 'vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { vSelectInput } from '../../lib/utils'
import type { ScanStudentMatchOption } from '../../api/scan-grading'
import { matchesStudentText, studentSearchLimit } from '../../utils/student-search'
import { formatClassName } from '../../utils/class-label'

type StudentMatchOption = Omit<ScanStudentMatchOption, 'pinyin_initials' | 'pinyin_full'>
  & Partial<Pick<ScanStudentMatchOption, 'pinyin_initials' | 'pinyin_full'>>

const props = defineProps<{
  modelValue?: number
  students: StudentMatchOption[]
  placeholder?: string
  ariaLabel?: string
  disabled?: boolean
  assigned?: Record<number, string>
}>()
const emit = defineEmits<{ 'update:modelValue': [value: number | undefined] }>()
const host = ref<HTMLElement | null>(null)
const listId = useId()
const popupClass = 'student-match-select-popup-' + listId
const query = ref('')
const isOpen = ref(false)
const activeOptionId = ref<string>()
const selectedStudent = computed(() => props.students.find(student => student.id === props.modelValue))

function optionLabel(student: StudentMatchOption): string {
  return [student.name, student.student_code, formatClassName(student.class_name)].filter(Boolean).join(' · ')
}
const selectedLabel = computed(() => selectedStudent.value ? optionLabel(selectedStudent.value) : '')
const orderedStudents = computed(() => props.students
  .map((student, index) => ({ student, index }))
  .sort((a, b) => Number(Boolean(props.assigned?.[a.student.id]))
    - Number(Boolean(props.assigned?.[b.student.id])) || a.index - b.index)
  .map(entry => entry.student))
const matches = computed(() => query.value === selectedLabel.value ? orderedStudents.value
  : orderedStudents.value.filter(student => matchesStudentText(student, query.value)))
const visibleStudents = computed(() => matches.value.slice(0, studentSearchLimit))
const visibleStudentIds = computed(() => new Set(visibleStudents.value.map(student => student.id)))
function filterStudent(_words: string, option: SelectOption): boolean {
  return 'value' in option && visibleStudentIds.value.has(Number(option.value))
}
function syncHighlight(): void {
  void nextTick(() => {
    const popup = document.getElementsByClassName(popupClass)[0]
    const list = popup?.querySelector('.t-select__list')
    list?.setAttribute('id', listId)
    list?.setAttribute('role', 'listbox')
    activeOptionId.value = popup?.querySelector('.t-select-option__hover, .t-select-option--hover')?.id || undefined
  })
}
function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && isOpen.value && !event.isComposing) {
    event.preventDefault()
    event.stopPropagation()
    closeList()
    return
  }
  // 搜索后直接按回车时，继续采用原有的首项确认规则。
  if (event.key === 'Enter' && !event.isComposing && !event.defaultPrevented && isOpen.value && !props.disabled) {
    const popup = document.getElementsByClassName(popupClass)[0]
    const option = popup?.querySelector<HTMLElement>('.t-select-option__hover, .t-select-option--hover')
      ?? popup?.querySelector<HTMLElement>('.t-select-option')
    if (visibleStudents.value.some(student => option?.id === listId + '-' + student.id)) {
      event.preventDefault()
      option?.click()
    }
  }
  syncHighlight()
}
function blurList(): void {
  window.setTimeout(() => { if (!host.value?.contains(document.activeElement)) closeList() }, 100)
}
function openList(): void {
  if (isOpen.value || props.disabled) return
  isOpen.value = true
  query.value = selectedLabel.value
  void nextTick(() => host.value?.querySelector<HTMLInputElement>('input')?.select())
  syncHighlight()
}
function closeList(): void {
  isOpen.value = false
  activeOptionId.value = undefined
  query.value = selectedLabel.value
}
function popupChanged(visible: boolean): void { if (visible) openList(); else closeList() }
function inputChanged(value: string): void { query.value = value; activeOptionId.value = undefined }
function choose(value: SelectValue): void { emit('update:modelValue', typeof value === 'number' ? value : undefined) }
function clearSelection(): void {
  emit('update:modelValue', undefined)
  query.value = ''
  isOpen.value = true
  void nextTick(() => host.value?.querySelector<HTMLInputElement>('input')?.focus())
  syncHighlight()
}
watch(() => [props.modelValue, props.students] as const, () => {
  if (!isOpen.value) query.value = selectedLabel.value
}, { immediate: true, deep: true })
watch(() => props.disabled, disabled => { if (disabled) closeList() })
</script>

<template>
  <div ref="host" class="student-match-select">
    <TSelect v-select-input class="app-select" :value="modelValue" :input-value="query"
      :input-props="{ value: isOpen ? query : selectedLabel }"
      :disabled="disabled" filterable :filter="filterStudent" :popup-visible="isOpen && !disabled"
      :placeholder="placeholder ?? '姓名、学号、班级或拼音'" :empty="students.length ? '没有匹配的学生' : '没有可选学生，请核对名单'"
      :aria-label="ariaLabel ?? placeholder ?? '选择学生'" role="combobox" aria-haspopup="listbox"
      :aria-expanded="isOpen && !disabled" :aria-controls="listId" :aria-activedescendant="activeOptionId"
      :popup-props="{ overlayClassName: popupClass }" @focus="openList" @change="choose"
      @input-change="inputChanged" @popup-visible-change="popupChanged" @keydown="onKeydown" @blur="blurList">
      <TOption v-for="student in visibleStudents" :id="listId + '-' + student.id" :key="student.id"
        :value="student.id" :label="optionLabel(student)" role="option" :aria-selected="student.id === modelValue">
        <div class="student-match-select__option">
          <strong>{{ student.name }}</strong>
          <span>{{ [student.student_code, formatClassName(student.class_name)].filter(Boolean).join(' · ') }}</span>
          <span v-if="assigned?.[student.id]" class="student-match-select__assigned">已归属：{{ assigned[student.id] }}</span>
        </div>
      </TOption>
      <template v-if="matches.length > studentSearchLimit" #panelBottomContent>
        <p class="student-match-select__limit">仅显示前 {{ studentSearchLimit }} 人，可输入学号或班级缩小范围。</p>
      </template>
      <template #suffix>
        <AppIconButton size="compact" v-if="modelValue" label="清除已选学生" icon="close" :disabled="disabled"
          class="student-match-select__clear" @mousedown.prevent @click.stop="clearSelection" />
      </template>
    </TSelect>
  </div>
</template>

<style scoped>
.student-match-select { flex: 0 1 18rem; min-width: 13rem; }
.student-match-select__option { display: grid; gap: 0; min-width: 0; overflow-wrap: anywhere; }
.student-match-select__limit { margin: 0; padding: var(--space-2); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.student-match-select__option > span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.student-match-select__option > .student-match-select__assigned { color: var(--color-warning); }
</style>
