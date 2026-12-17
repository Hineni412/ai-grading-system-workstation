<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
const curriculumScope = useCurriculumScopeStore()
defineProps<{ knowledgeTraining: boolean }>()
const emit = defineEmits<{ change: [value: unknown] }>()
</script>

<template>
  <TSelect v-select-input class="app-select"
    id="current-curriculum-volume"
    :value="curriculumScope.selectedVolumeId ?? ''"
    :disabled="curriculumScope.loadState === 'loading' || curriculumScope.loadState === 'error'"
    @change="emit('change', $event)"
  >
    <TOption value="" :label="(knowledgeTraining ? '请选择教学学期' : '未选择（显示全部）')" />
    <TOption v-for="volume in curriculumScope.volumes" :key="volume.id" :value="volume.id" :label="(volume.label)" />
  </TSelect>
</template>
