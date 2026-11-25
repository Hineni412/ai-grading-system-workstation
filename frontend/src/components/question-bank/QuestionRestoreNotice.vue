<script setup lang="ts">
import AppButton from '../design-system/AppButton.vue'
import { useQuestionBankStore } from '../../stores/question-bank'

const bank = useQuestionBankStore()
</script>

<template>
  <div v-if="bank.lastDeleted" class="qb-restore-notice">
    <span role="status">{{ bank.lastDeleted.restoreError || '题目已移出当前题库。' }}</span>
    <AppButton variant="ghost" size="small" :disabled="bank.writeState === 'saving'" @click="bank.restoreLastDeleted()">立即恢复</AppButton>
  </div>
</template>

<style scoped>
.qb-restore-notice {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-2);
  color: var(--color-warning);
  font-size: var(--font-size-caption);
}
</style>
