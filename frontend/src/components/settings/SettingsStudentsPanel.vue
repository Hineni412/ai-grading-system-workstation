<script setup lang="ts">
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
    <StudentRosterTable ref="table" v-model:position="position" />
    <StudentInspector @closed="table?.restoreFocus()" />
  </section>
</template>
