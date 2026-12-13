<script setup lang="ts">
import { inject, ref } from 'vue'
import { examPickerKey } from '../../composables/useSessionSwitch'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'

const curriculum = useCurriculumScopeStore()
const picker = inject(examPickerKey, ref(false))
</script>

<template>
  <StatePanel v-if="curriculum.loadState === 'error'" kind="error" :title="curriculum.errorMessage"
    retry-label="重新读取学期" @retry="curriculum.initialize()" />
  <StatePanel v-else-if="curriculum.loadState !== 'ready'" kind="loading" title="正在读取教学学期…" />
  <StatePanel v-else kind="empty" title="请先选择教学学期" description="学情与训练范围按所选学期汇总。">
    <template #actions><AppButton variant="primary" @click="picker = true">选择教学学期</AppButton></template>
  </StatePanel>
</template>
