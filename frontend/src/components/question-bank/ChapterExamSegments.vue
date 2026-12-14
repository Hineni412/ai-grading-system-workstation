<script setup lang="ts">
import type { ChapterExamCellColumn, ChapterExamStageCells } from '../../api/question-bank'
import { tiers, tierNames } from './chapterExamData'

defineProps<{ cells: ChapterExamStageCells; label: string; maximum: number }>()
defineEmits<{ pick: [tier: ChapterExamCellColumn] }>()
</script>

<template>
  <div class="ce-segments">
    <template v-for="tier in tiers" :key="tier">
      <button v-if="cells[tier].length" type="button" :class="tier"
        :style="{ width: Math.min(100, cells[tier].length * 100 / (maximum || 1)) + '%' }"
        :title="label + ' · ' + tierNames[tier] + ' ' + cells[tier].length + ' 题'"
        :aria-label="label + ' · ' + tierNames[tier] + ' ' + cells[tier].length + ' 题'"
        @click="$emit('pick', tier)">
        {{ cells[tier].length >= maximum * .12 ? cells[tier].length : '' }}
      </button>
    </template>
    <span v-if="!tiers.some(tier => cells[tier].length)">—</span>
  </div>
</template>
