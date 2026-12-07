<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import { useStudentRosterStore } from '../../stores/students'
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
watch(() => roster.selectedStudent?.id, () => {
  const student = roster.selectedStudent
  form.student_code = student?.student_code ?? ''; form.name = student?.name ?? ''; form.class_name = student?.class_name ?? ''
  deleteConfirmation.value = ''
}, { immediate: true })
const canDelete = computed(() => roster.deletionState === 'ready' && deleteConfirmation.value === roster.selectedStudent?.student_code)
const busy = computed(() => saving.value || roster.deletionState === 'deleting')
function close() { if (!busy.value) roster.selectStudent(null) }
async function save() {
  if (busy.value) return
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
  <AppDialog :open="Boolean(roster.selectedStudent)" title="编辑学生" class="student-edit-dialog" :dismissible="!busy" @open-auto-focus="focusName" @update:open="value => { if (!value) close() }">
    <form v-if="roster.selectedStudent" id="student-edit-form" class="student-edit-dialog__form" @submit.prevent="save">
      <div class="student-edit-dialog__fields">
        <label class="settings-field"><span>学号</span><input v-model.trim="form.student_code" class="app-input" name="student-code" required :disabled="busy"></label>
        <label class="settings-field"><span>班级</span><input v-model.trim="form.class_name" class="app-input" name="student-class" placeholder="选填" :disabled="busy"></label>
        <label class="settings-field student-edit-dialog__name"><span>姓名</span><input ref="nameInput" v-model.trim="form.name" class="app-input" name="student-name" required :disabled="busy"></label>
      </div>
      <section class="student-danger" aria-label="删除学生">
        <AppButton v-if="roster.deletionState === 'idle' || roster.deletionState === 'loading' || roster.deletionState === 'error'"
          variant="disclosure" size="small" data-action="review-deletion"
          :loading="roster.deletionState === 'loading'" loading-label="正在核对关联记录"
          @click="roster.loadDeletionImpact()">查看删除影响</AppButton>
        <template v-if="roster.deletionImpact">
          <p>将删除 {{ roster.deletionImpact.counts.deleted_results }} 份成绩、{{ roster.deletionImpact.counts.deleted_details }} 条评分明细、{{ roster.deletionImpact.counts.deleted_annotations }} 条批注记录和 {{ roster.deletionImpact.counts.deleted_attendance }} 条考勤记录，并解除 {{ roster.deletionImpact.counts.unlinked_papers }} 份答卷与该生的关联。删除前会自动备份。</p>
          <label class="settings-field"><span>输入学号 {{ roster.selectedStudent.student_code }} 确认</span><input v-model="deleteConfirmation" class="app-input" name="delete-confirmation" autocomplete="off" :disabled="busy"></label>
          <AppButton variant="danger" data-action="delete-student" :disabled="!canDelete || busy"
            :loading="roster.deletionState === 'deleting'" loading-label="正在备份并删除"
            @click="roster.deleteSelected()">备份并删除</AppButton>
        </template>
      </section>
      <FeedbackBanner v-if="roster.errorMessage" role="alert" tone="error" :description="roster.errorMessage" />
    </form>
    <template #footer>
      <AppButton variant="secondary" :disabled="busy" @click="close">取消</AppButton>
      <AppButton variant="primary" type="submit" form="student-edit-form" data-action="save-student"
        :disabled="!form.student_code || !form.name || busy" :loading="saving" loading-label="正在保存学生资料">保存</AppButton>
    </template>
  </AppDialog>
</template>
