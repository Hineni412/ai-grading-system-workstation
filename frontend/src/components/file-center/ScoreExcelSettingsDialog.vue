<script setup lang="ts">
import { computed, ref } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import type { ResultsCenterStudent } from '../../api/results-center'
import { emptyStudentSearch, matchesStudent, type StudentSearchFilter } from '../../utils/student-search'
import { formatClassName } from '../../utils/class-label'

const props = defineProps<{
  eligibleStudents: ResultsCenterStudent[]
  hiddenCount: number
  visibleCount: number
  submitting: boolean
  error?: string
}>()
const emit = defineEmits<{
  close: []
  submit: []
}>()

const hideBottomEnabled = defineModel<boolean>('hideBottomEnabled', { required: true })
const hideBottomN = defineModel<number>('hideBottomN', { required: true })
const bottomInput = ref(String(hideBottomN.value))
const invalidCount = computed(() => hideBottomEnabled.value && (
  !bottomInput.value.trim() || !Number.isInteger(Number(bottomInput.value))
  || Number(bottomInput.value) < 0 || Number(bottomInput.value) > 100
))
function changeCount(event: Event) {
  if (!(event.target instanceof HTMLInputElement)) return
  bottomInput.value = event.target.value
  if (!invalidCount.value) hideBottomN.value = event.target.valueAsNumber
}
const manualHideEnabled = defineModel<boolean>('manualHideEnabled', { required: true })
const manualHiddenStudentIds = defineModel<number[]>('manualHiddenStudentIds', { required: true })
const manualStudentSearch = defineModel<StudentSearchFilter>('manualStudentSearch', { required: true })
const filteredManualStudents = computed(() => props.eligibleStudents.filter(student => matchesStudent(student, manualStudentSearch.value)))
const manualCount = computed(() => props.eligibleStudents.filter(s => manualHiddenStudentIds.value.includes(s.student_id)).length)
</script>

<template>
  <AppDialog
    open
    title="成绩表 · 精简打印姓名"
    width="wide"
    :dismissible="!props.submitting"
    data-testid="excel-settings-dialog"
    @update:open="emit('close')"
  >
    <form id="score-excel-settings" class="excel-settings-form" @submit.prevent="!invalidCount && !submitting && emit('submit')">
      <p class="excel-settings-dialog__explanation">
        均分、得分率、失分人数和排名始终统计全部正常参考且已完整批改的学生。下面的选择只影响每道题打印哪些失分学生姓名。
      </p>

      <div class="excel-settings-preview" aria-label="导出设置预览" aria-live="polite">
        <div>
          <span>正式统计</span>
          <strong data-testid="excel-preview-statistical">
            {{ eligibleStudents.length }} 人
          </strong>
        </div>
        <div>
          <span>最多隐藏姓名</span>
          <strong data-testid="excel-preview-hidden">
            {{ invalidCount ? '—' : `${hiddenCount} 人` }}
          </strong>
        </div>
        <div>
          <span>仍可显示姓名</span>
          <strong data-testid="excel-preview-visible">
            {{ invalidCount ? '—' : `${visibleCount} 人` }}
          </strong>
        </div>
      </div>

      <fieldset class="excel-settings-group" :disabled="submitting">
        <legend>自动精简</legend>
        <div class="excel-settings-checkline">
          <TCheckbox v-model="hideBottomEnabled" data-testid="excel-hide-bottom-enabled">每班隐藏总分最后</TCheckbox>
          <input class="app-input"
            :value="bottomInput"
            @input="changeCount"
            type="number"
            required
            :aria-invalid="invalidCount"
            :aria-describedby="invalidCount ? 'excel-count-error' : undefined"
            min="0"
            max="100"
            step="1"
            data-testid="excel-hide-bottom-n"
            :disabled="!hideBottomEnabled"
            aria-label="每班隐藏最后人数"
          >
          <span>名</span>
          <span class="file-center__row-notes">班内完整成绩人数不超过这个数时，不自动隐藏。</span>
        </div>
      </fieldset>

      <fieldset class="excel-settings-group" :disabled="submitting">
        <legend>手动补充</legend>
        <TCheckbox class="excel-settings-checkline" v-model="manualHideEnabled" data-testid="excel-manual-enabled">

          <span>手动隐藏指定学生姓名<template v-if="manualHideEnabled"> · 已选 {{ manualCount }} 人</template></span>
        </TCheckbox>
        <template v-if="manualHideEnabled">
          <div class="excel-settings-search">
            <label for="excel-student-search">查找学生</label>
            <StudentSearchInput
              v-model="manualStudentSearch"
              input-id="excel-student-search"
              test-id="excel-student-search"
              label="查找学生"
              :students="eligibleStudents"
            />
          </div>
          <div
            v-if="filteredManualStudents.length"
            class="excel-settings-students"
            data-testid="excel-student-options"
          >
            <TCheckbox v-for="student in filteredManualStudents" :key="student.student_id" :checked="manualHiddenStudentIds.includes(student.student_id)" @change="checked => manualHiddenStudentIds = checked ? [...manualHiddenStudentIds, student.student_id] : manualHiddenStudentIds.filter(value => value !== student.student_id)" :value="student.student_id" :data-testid="`excel-student-${student.student_id}`">

              <span>
                <strong>{{ student.student_name }}</strong>
                {{ student.student_code || '无学号' }} · {{ formatClassName(student.class_name) }} · {{ student.current_score }} 分
              </span>
            </TCheckbox>
          </div>
          <StatePanel v-else kind="empty" compact :title="eligibleStudents.length ? '没有匹配的学生' : '本场暂无成绩完整的学生'">
            <template v-if="eligibleStudents.length" #actions>
              <AppButton size="small" @click="manualStudentSearch = emptyStudentSearch">清除搜索</AppButton>
            </template>
          </StatePanel>
        </template>
      </fieldset>

    </form>
    <template #footer>
      <p v-if="invalidCount" id="excel-count-error" class="file-center__error" role="alert">每班隐藏人数须为 0 至 100 的整数。</p>
      <p v-else-if="error" class="file-center__error app-notice" role="alert">{{ error }}</p>
      <span v-else class="excel-settings-dialog__summary">最多隐藏 {{ hiddenCount }} 人姓名，统计人数不变</span>
      <AppButton :disabled="submitting" @click="emit('close')">取消</AppButton>
      <AppButton variant="primary" type="submit" form="score-excel-settings" data-testid="submit-score-excel"
        :disabled="invalidCount" :loading="submitting" loading-label="正在提交">生成成绩表</AppButton>
    </template>
  </AppDialog>
</template>
