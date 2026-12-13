<script setup lang="ts">
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import { onMounted, ref } from 'vue'
import StudentInspector from '../students/StudentInspector.vue'
import StudentRosterTable from '../students/StudentRosterTable.vue'
import { useStudentRosterStore } from '../../stores/students'
import '../../styles/students.css'
const position = defineModel<{ top: number; active?: number }>('position')
const table = ref<InstanceType<typeof StudentRosterTable>>()
const roster = useStudentRosterStore()
onMounted(() => { void roster.load({ page: roster.page, page_size: 200 }) })
</script>
<template>
  <section aria-label="学生名单">
    <FeedbackBanner v-if="roster.errorMessage && roster.loadState !== 'error' && !roster.selectedStudent && roster.importState === 'idle'" role="alert" tone="error" :description="roster.errorMessage" />
    <FeedbackBanner v-if="roster.noticeMessage" role="status" tone="success" dismissible @dismiss="roster.noticeMessage = ''" :description="roster.noticeMessage" />
    <StudentRosterTable ref="table" v-model:position="position" />
    <StudentInspector @closed="table?.restoreFocus()" />
  </section>
</template>
