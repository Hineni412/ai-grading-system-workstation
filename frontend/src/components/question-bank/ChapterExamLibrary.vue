<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight } from '@lucide/vue'
import type { ChapterExamProfile, ChapterExamSection, ChapterExamSkillRow } from '../../api/question-bank'
import AppDialog from '../design-system/AppDialog.vue'
import { examTargetName, typicalCardsOf } from './chapterExamTypical'
import { tierNames } from './chapterExamData'

const props = defineProps<{ profile: ChapterExamProfile }>()
defineEmits<{ close: []; select: [section: ChapterExamSection, skill: ChapterExamSkillRow] }>()
const search = ref('')
const chapter = ref('')
const catalog = computed(() => props.profile.chapters.flatMap(c =>
  c.sections.map(s => ({ c, s, cards: typicalCardsOf(s) }))))
const results = computed(() => {
  const query = search.value.trim().toLowerCase()
  return catalog.value.filter(({ c }) => !chapter.value || c.id === chapter.value)
    .map(({ c, s, cards }) => ({
      c, s, cards: cards.filter(({ row }) =>
        [c.label, s.label, examTargetName(row)].some(name => name.toLowerCase().includes(query))),
    })).filter(group => group.cards.length)
})
const count = computed(() => results.value.reduce((sum, r) => sum + r.cards.length, 0))
</script>

<template>
  <AppDialog open title="全册典型题卡" width="wide" @update:open="!$event && $emit('close')">
    <div class="ce-filters">
      <input v-model="search" type="search" aria-label="搜索题卡" placeholder="搜索小节、题型或关键步骤" />
      <select v-model="chapter" aria-label="筛选章节">
        <option value="">全部章节</option>
        <option v-for="c in profile.chapters" :key="c.id" :value="c.id">{{ c.label }}</option>
      </select>
      <span>{{ count }} 张</span>
    </div>
    <div class="ce-catalog">
      <div v-for="{c,s,cards} in results" :key="s.id">
        <h3>{{ c.label }}　/　{{ s.label }}</h3>
        <button v-for="card in cards" :key="card.cardKey" type="button" @click="$emit('select',s,card.row)">
          {{ examTargetName(card.row) }}<span class="ce-spacer" />
          <small>{{ card.row.typical.map(t => tierNames[t.tier]).join(' · ') }}</small>
          {{ card.row.total }} 道真题<ChevronRight :size="16" />
        </button>
      </div>
      <p v-if="!count" class="ce-blank">暂无匹配的典型题卡</p>
    </div>
  </AppDialog>
</template>
