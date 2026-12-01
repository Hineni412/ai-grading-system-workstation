<script setup lang="ts">
import { computed } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import type { ResultsCenterStudent } from '../../api/results-center'
import { matchesStudent, type StudentSearchFilter } from '../../utils/student-search'

const props = defineProps<{
  eligibleStudents: ResultsCenterStudent[]
  hiddenCount: number
  visibleCount: number
  submitting: boolean
}>()
const emit = defineEmits<{
  close: []
  submit: []
}>()

const hideBottomEnabled = defineModel<boolean>('hideBottomEnabled', { required: true })
const hideBottomN = defineModel<number>('hideBottomN', { required: true })
const manualHideEnabled = defineModel<boolean>('manualHideEnabled', { required: true })
const manualHiddenStudentIds = defineModel<number[]>('manualHiddenStudentIds', { required: true })
const manualStudentSearch = defineModel<StudentSearchFilter>('manualStudentSearch', { required: true })
const filteredManualStudents = computed(() => props.eligibleStudents.filter(student => matchesStudent(student, manualStudentSearch.value)))
</script>

<template>
  <AppDialog
    open
    title="精简打印姓名，不改变成绩统计"
    width="wide"
    :dismissible="!props.submitting"
    data-testid="excel-settings-dialog"
    @update:open="emit('close')"
  >
    <form @submit.prevent="emit('submit')">
      <p class="excel-settings-dialog__explanation">
        均分、得分率、失分人数和排名始终统计全部正常参考且已完整批改的学生。下面的选择只影响每道题打印哪些失分学生姓名。
      </p>

      <div class="excel-settings-preview" aria-label="导出设置预览">
        <div>
          <span>正式统计</span>
          <strong data-testid="excel-preview-statistical">
            {{ eligibleStudents.length }} 人
          </strong>
        </div>
        <div>
          <span>最多隐藏姓名</span>
          <strong data-testid="excel-preview-hidden">
            {{ hiddenCount }} 人
          </strong>
        </div>
        <div>
          <span>仍可显示姓名</span>
          <strong data-testid="excel-preview-visible">
            {{ visibleCount }} 人
          </strong>
        </div>
      </div>

      <fieldset class="excel-settings-group">
        <legend>自动精简</legend>
        <TCheckbox class="excel-settings-checkline" v-model="hideBottomEnabled" data-testid="excel-hide-bottom-enabled">

          <span>每班隐藏总分最后</span>
          <input class="app-input"
            v-model.number="hideBottomN"
            type="number"
            min="0"
            max="100"
            step="1"
            data-testid="excel-hide-bottom-n"
            :disabled="!hideBottomEnabled"
            aria-label="每班隐藏最后人数"
          >
          <span>名</span>
        </TCheckbox>
              </fieldset>

      <fieldset class="excel-settings-group">
        <legend>手动补充</legend>
        <TCheckbox class="excel-settings-checkline" v-model="manualHideEnabled" data-testid="excel-manual-enabled">

          <span>另外手动隐藏指定学生姓名</span>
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
                {{ student.student_code || '无学号' }} · {{ student.class_name || '未分班' }} · {{ student.current_score }} 分
              </span>
            </TCheckbox>
          </div>
          <StatePanel v-else kind="empty" compact :title="eligibleStudents.length ? '没有匹配的完整成绩学生。' : '完整成绩读取完成后，可在这里手动选择学生。'" />
        </template>
      </fieldset>

      <div class="excel-settings-dialog__actions">
        <div>
          <AppButton variant="secondary"
            :disabled="submitting"
            @click="emit('close')"
          >
            取消
          </AppButton>
          <AppButton variant="primary" type="submit"
            data-testid="submit-score-excel"
            :disabled="submitting"
          >
            生成成绩表
          </AppButton>
        </div>
      </div>
    </form>
  </AppDialog>
</template>
