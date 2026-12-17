<script setup lang="ts">
import StatusBadge from '../StatusBadge.vue'
import type { Example } from './examples'
defineProps<{ rows: Example[] }>()
defineEmits<{ inspect: [student: Example] }>()
const questions = [{ key: 'q13', max: 8 }, { key: 'q16', max: 12 }] as const
</script>

<template>
  <div class="yz-table-wrap">
    <table class="app-table app-table--interactive yz-table" aria-label="模拟考试成绩">
      <thead><tr><th>学生</th><th>班级</th><th class="is-num">第 13 题</th><th class="is-num">第 16 题</th>
        <th class="is-num">总分</th><th class="is-num">评分状态</th></tr></thead>
      <tbody>
        <tr v-for="row in rows" :key="row.name">
          <td><button class="yz-link" @click="$emit('inspect', row)">{{ row.name }}</button></td>
          <td>{{ row.group }} 班</td>
          <td v-for="{ key, max } in questions" :key="key" class="is-num">
            <span :class="row[key] === max ? 'yz-full' : row[key] === 0 ? 'yz-zero' : 'yz-partial'" :title="'满分 ' + max + ' 分'">{{ row[key] }}</span>
          </td>
          <td class="is-num"><b>{{ row.total }}</b></td>
          <td class="is-num"><StatusBadge v-bind="row.status" /></td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
