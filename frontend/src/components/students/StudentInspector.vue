<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import { useStudentRosterStore } from '../../stores/students'
const emit = defineEmits<{ closed: [] }>()
const roster = useStudentRosterStore()
const form = reactive({ student_code: '', name: '', class_name: '' })
const deleteConfirmation = ref('')
const saving = ref(false)
const nameInput = ref<HTMLInputElement | null>(null)
function focusName(event: Event) {
  if (!nameInput.value) return
  event.preventDefault()
  nameInput.value.focus()
}
const deleteOpen = ref(false)
const reviewButton = ref<InstanceType<typeof AppButton>>()
watch(() => roster.deletionState, state => {
  if (deleteOpen.value && (state === 'ready' || state === 'error') && document.activeElement === document.body) {
    reviewButton.value?.focus()
  }
}, { flush: 'post' })
function resetForm() {
  const student = roster.selectedStudent
  form.student_code = student?.student_code ?? ''; form.name = student?.name ?? ''; form.class_name = student?.class_name ?? ''
  deleteConfirmation.value = ''
  deleteOpen.value = false
}
watch(() => roster.selectedStudent?.id, resetForm, { immediate: true })
const edited = computed(() => {
  const student = roster.selectedStudent
  return student && (form.name !== student.name || form.student_code !== student.student_code || form.class_name !== (student.class_name ?? ''))
})
function reviewDeletion() {
  if (busy.value || roster.deletionState === 'loading') return
  deleteConfirmation.value = ''
  deleteOpen.value = !deleteOpen.value || roster.deletionState === 'error'
  if (deleteOpen.value) void roster.loadDeletionImpact()
}
const canDelete = computed(() => deleteOpen.value && roster.deletionState === 'ready' &&
  deleteConfirmation.value === roster.selectedStudent?.student_code &&
  roster.deletionImpact?.student.student_code === roster.selectedStudent?.student_code)
const busy = computed(() => saving.value || roster.deletionState === 'deleting')
function close() { if (!busy.value) roster.selectStudent(null) }
async function removeStudent() {
  if (!canDelete.value || busy.value) return
  if (!await roster.deleteSelected()) {
    deleteConfirmation.value = ''
    return
  }
  const page = roster.workspace?.items.length ? roster.page : Math.max(1, roster.page - 1)
  await roster.load({ page })
}
async function save() {
  if (busy.value || !form.student_code || !form.name) return
  saving.value = true
  try {
    if (await roster.saveStudent({ ...form, class_name: form.class_name.trim() || null })) {
      roster.selectStudent(null)
      await roster.load()
    }
  } finally { saving.value = false }
}
</script>
<template>
  <AppDialog :open="Boolean(roster.selectedStudent)" title="编辑学生" class="student-edit-dialog" :dismissible="!busy" :close-on-outside="!edited"
    @open-auto-focus="focusName" @close-auto-focus="emit('closed')" @update:open="value => { if (!value) close() }">
    <template v-if="roster.selectedStudent">
    <form id="student-edit-form" class="student-edit-dialog__form" @submit.prevent="save" @keydown.ctrl.s.exact.prevent="save">
      <div class="student-edit-dialog__fields">
        <label class="settings-field"><span>学号</span><input v-model.trim="form.student_code" class="app-input" name="student-code" required :disabled="busy"></label>
        <label class="settings-field"><span>班级</span><input v-model.trim="form.class_name" class="app-input" name="student-class" placeholder="选填" :disabled="busy"></label>
        <label class="settings-field student-edit-dialog__name"><span>姓名</span><input ref="nameInput" v-model.trim="form.name" class="app-input" name="student-name" required :disabled="busy"></label>
      </div>
    </form>
      <section class="student-danger" aria-label="删除学生">
        <AppButton ref="reviewButton" variant="disclosure" size="small" data-action="review-deletion" :disabled="busy"
          :aria-expanded="deleteOpen && roster.deletionState !== 'error'"
          :loading="roster.deletionState === 'loading'" loading-label="正在核对关联记录"
          @click="reviewDeletion">{{ roster.deletionState === 'error' ? '重新查看删除影响' : deleteOpen ? '收起删除影响' : '查看删除影响' }}</AppButton>
        <Transition name="fx-disclosure">
        <div v-if="deleteOpen && roster.deletionImpact && (roster.deletionState === 'ready' || roster.deletionState === 'deleting')" class="student-danger__details">
          <strong>将删除 {{ roster.deletionImpact.student.name }}（{{ roster.deletionImpact.student.student_code }}）</strong>
          <p>将删除 {{ roster.deletionImpact.counts.deleted_results }} 份成绩、{{ roster.deletionImpact.counts.deleted_details }} 条评分明细、{{ roster.deletionImpact.counts.deleted_annotations }} 条批注记录和 {{ roster.deletionImpact.counts.deleted_attendance }} 条考勤记录，并解除 {{ roster.deletionImpact.counts.unlinked_papers }} 份答卷与该生的关联。删除前会自动备份。</p>
          <FeedbackBanner v-if="roster.deletionImpact.student.student_code !== roster.selectedStudent.student_code" tone="warning" description="学号已变化，请关闭并刷新名单后重新确认。" />
          <label v-else class="settings-field"><span>输入学号 {{ roster.selectedStudent.student_code }} 确认</span><input v-model="deleteConfirmation" class="app-input" name="delete-confirmation" autocomplete="off" :disabled="busy"></label>
          <AppButton variant="danger" data-action="delete-student" :disabled="!canDelete || busy"
            :loading="roster.deletionState === 'deleting'" loading-label="正在备份并删除"
            @click="removeStudent">备份并删除</AppButton>
        </div>
        </Transition>
      </section>
      <FeedbackBanner v-if="roster.errorMessage" role="alert" tone="error" :description="roster.errorMessage" />
    </template>
    <template #footer>
      <AppButton v-if="edited" variant="ghost" class="student-edit-revert" :disabled="busy" @click="resetForm">还原资料</AppButton>
      <AppButton variant="secondary" :disabled="busy" @click="close">取消</AppButton>
      <AppButton variant="primary" type="submit" form="student-edit-form" data-action="save-student" title="保存学生资料（Ctrl+S）"
        :disabled="!form.student_code || !form.name || busy" :loading="saving" loading-label="正在保存学生资料">保存</AppButton>
    </template>
  </AppDialog>
</template>
