<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, ref, watch } from 'vue'
import type { TrainingScanBatch, TrainingScanPage } from '../../api/training'
import { issueLabel } from '../../features/training/training-return'
import AppButton from '../design-system/AppButton.vue'
const props = defineProps<{ batch: TrainingScanBatch; page: TrainingScanPage; busy: boolean }>()
const emit = defineEmits<{ resolve: [action: 'match' | 'replace' | 'dismiss', paperId: string, pageNumber: number] }>()
const paperId = ref(''), pageNumber = ref(1)
watch(() => props.page.scan_page_id, () => {
  const missing = props.batch.submissions.find(s => s.status === 'manual_review' && s.missing_pages.length)
  paperId.value = missing?.paper_instance_id ?? ''; pageNumber.value = missing?.missing_pages[0] ?? 1
}, { immediate: true })
const target = computed(() => props.batch.candidates.find(c => c.paper_instance_id === paperId.value))
const validPage = computed(() => Boolean(target.value && Number.isInteger(pageNumber.value) && pageNumber.value >= 1 && pageNumber.value <= target.value.total_pages))
</script>
<template>
  <div class="return-issue-form">
    <p>{{ issueLabel(page.issue_code) }}</p>
    <label>匹配到
      <TSelect v-select-input v-model="paperId" class="app-select" aria-label="匹配到学生训练卷" :disabled="busy">
        <TOption value="" label="请选择学生训练卷" />
        <TOption v-for="c in batch.candidates" :key="c.paper_instance_id" :value="c.paper_instance_id"
          :label="(c.student_name || c.student_code || c.student_id) + ' · 第 ' + c.series_version + ' 次出卷'" />
      </TSelect>
    </label>
    <label>页码{{ target ? `（共 ${target.total_pages} 页）` : '' }}
      <input v-model.number="pageNumber" class="app-input" type="number" min="1" :max="target?.total_pages"
        :aria-invalid="Boolean(target && !validPage)" :disabled="busy || !target">
    </label>
    <p v-if="!batch.candidates.length" role="status">本批次没有可匹配的训练卷。</p>
    <p v-else-if="target && !validPage" role="status">请填写 1 到 {{ target.total_pages }} 之间的整数。</p>
    <div>
      <AppButton variant="primary" :disabled="busy || !validPage" @click="emit('resolve', 'match', paperId, pageNumber)">人工匹配</AppButton>
      <AppButton variant="secondary" :disabled="busy || !validPage" @click="emit('resolve', 'replace', paperId, pageNumber)">明确替换该页</AppButton>
      <AppButton variant="ghost" :disabled="busy" @click="emit('resolve', 'dismiss', paperId, pageNumber)">忽略此页</AppButton>
    </div>
  </div>
</template>
<style scoped>
.return-issue-form{display:grid;gap:var(--space-4);font-size:var(--font-size-dense)}p{margin:0;color:var(--color-warning)}label{display:grid;gap:var(--space-2)}input{max-width:100px}.app-select{min-width:0;max-width:100%}.return-issue-form>div{display:flex;flex-wrap:wrap;gap:var(--space-2)}
</style>
