<script setup lang="ts">
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetDescription, SheetFooter } from '../../ui/sheet'
import type { Example } from './examples'
import StatusBadge from '../StatusBadge.vue'
import AppButton from '../AppButton.vue'

defineProps<{ student?: Example }>()
defineEmits<{ close: [] }>()
</script>

<template>
  <Sheet :open="!!student" @update:open="value => { if (!value) $emit('close') }">
    <SheetContent class="yz-sheet">
      <SheetHeader>
        <SheetTitle>{{ student?.name }} · 成绩详情</SheetTitle>
        <SheetDescription>九年级数学 · {{ student?.group }} 班 · 模拟数据</SheetDescription>
      </SheetHeader>
      <div v-if="student" class="yz-sheet-body">
        <div class="yz-head"><strong>{{ student.total }} / 100 分</strong><StatusBadge v-bind="student.status" /></div>
        <div class="yz-type">第 13 题<span>解一元二次方程</span>{{ student.q13 }} / 8 分</div>
        <div class="yz-type">第 16 题<span>二次函数综合</span>{{ student.q16 }} / 12 分</div>
        <div class="yz-type">其余题目<span />{{ student.total - student.q13 - student.q16 }} / 80 分</div>
      </div>
      <SheetFooter><AppButton @click="$emit('close')">返回列表</AppButton></SheetFooter>
    </SheetContent>
  </Sheet>
</template>
