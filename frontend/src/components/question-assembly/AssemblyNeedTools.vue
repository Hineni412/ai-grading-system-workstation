<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, ListFilter, X } from '@lucide/vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { SliderRange, SliderRoot, SliderThumb, SliderTrack } from 'reka-ui'
import { useAssemblyAssistantStore } from '../../stores/assembly-assistant'
import AppButton from '../design-system/AppButton.vue'
import AssemblyPopover from './AssemblyPopover.vue'

defineProps<{
  options: string[]
  filterCount: number
  targetLabel: string
  exams: number
  extras: number
}>()
const active = defineModel<string>({ required: true })
const group = defineModel<'exam' | 'extra'>('group', { required: true })
const chapters = defineModel<string[]>('chapters', { required: true })
const uncovered = defineModel<boolean>('uncovered', { required: true })
const emit = defineEmits<{ reset: [] }>()
const assistant = useAssemblyAssistantStore()
const sortOptions = [['priority', '优先补讲'], ['weak', '薄弱人数'], ['rate', '得分率']] as const
const preview = ref<number[]>([])
watch([() => assistant.scoreRange, active], () => { preview.value = [...assistant.scoreRange] }, { immediate: true })
const rangeChanged = computed(() => assistant.scoreRange[0] !== 0 || assistant.scoreRange[1] !== 70)
const chapterLabel = computed(() => chapters.value.length > 1 ? `章节 ${chapters.value.length}` : chapters.value[0])

function applyRange([lo, hi]: number[]) {
  if (lo == null || hi == null) return
  if (lo !== assistant.scoreRange[0] || hi !== assistant.scoreRange[1]) assistant.scoreRange = [lo, hi]
}

function toggleChapter(chapter: string) {
  chapters.value = chapters.value.includes(chapter)
    ? chapters.value.filter(label => label !== chapter) : [...chapters.value, chapter]
}
</script>

<template>
  <div class="need-filters">
    <div class="ca-groups">
      <div v-if="extras || group === 'extra'" class="app-segmented ca-need-groups" role="group" :aria-label="targetLabel + '分组'">
        <button type="button" :aria-pressed="group === 'exam'" @click="group = 'exam'">有失分题 {{ exams }}</button>
        <button type="button" :aria-pressed="group === 'extra'" @click="group = 'extra'">其他需关注 {{ extras }}</button>
      </div>
      <span v-else class="ca-muted">有失分题 {{ exams }}</span>
      <AssemblyPopover v-model="active" name="filters" label="筛选要补的点"
        :trigger-class="filterCount ? 'ca-filter is-filtered' : 'ca-filter'">
        <template #trigger>
          <ListFilter :size="15" aria-hidden="true" />筛选<b v-if="filterCount">{{ filterCount }}</b>
        </template>
        <section v-if="options.length">
          <h3>章节（可多选）</h3>
          <div class="ca-chapter-list">
            <TCheckbox v-for="chapter in options" :key="chapter" :checked="chapters.includes(chapter)"
              @change="toggleChapter(chapter)">{{ chapter }}</TCheckbox>
          </div>
        </section>
        <section>
          <h3 class="ca-range-title">原题得分率区间<span>{{ preview[0] }}%–{{ preview[1] }}%</span></h3>
          <SliderRoot v-model="preview" :min="0" :max="100" :step="1" class="ca-score-range__slider" @value-commit="applyRange">
            <SliderTrack class="ca-score-range__track"><SliderRange class="ca-score-range__selection" /></SliderTrack>
            <SliderThumb class="ca-score-range__thumb" aria-label="原题得分率下限" :aria-valuetext="preview[0] + '%'" />
            <SliderThumb class="ca-score-range__thumb" aria-label="原题得分率上限" :aria-valuetext="preview[1] + '%'" />
          </SliderRoot>
          <div class="ca-presets" role="group" aria-label="得分率快捷范围">
            <button v-for="n in [50, 70, 100]" :key="n" type="button" :aria-pressed="preview[0] === 0 && preview[1] === n"
              @click="applyRange([0,n])">{{ n === 100 ? '全部' : '0%–' + n + '%' }}</button>
          </div>
        </section>
        <TCheckbox v-model="uncovered">只看未配题</TCheckbox>
        <div class="ca-filter-actions">
          <AppButton size="small" variant="ghost" @click="emit('reset')">重置筛选</AppButton>
          <AppButton size="small" variant="primary" @click="active = ''">完成</AppButton>
        </div>
      </AssemblyPopover>
    </div>
    <div v-if="filterCount" class="ca-filter-chips">
      <button v-if="chapters.length" type="button" :title="chapters.join('、')" aria-label="移除章节筛选" @click="chapters = []">
        <span>{{ chapterLabel }}</span><X :size="13" aria-hidden="true" />
      </button>
      <button v-if="rangeChanged" type="button" aria-label="恢复默认得分率范围" @click="applyRange([0,70])">
        {{ assistant.scoreRange[0] }}%–{{ assistant.scoreRange[1] }}% <X :size="13" aria-hidden="true" />
      </button>
      <button v-if="uncovered" type="button" aria-label="移除只看未配题" @click="uncovered = false">
        未配题 <X :size="13" aria-hidden="true" />
      </button>
    </div>
    <div class="ca-sort" role="group" :aria-label="targetLabel + '排序'">
      <span class="ca-muted">排序</span>
      <button v-for="[sort, label] in sortOptions" :key="sort" type="button" :aria-pressed="assistant.sort === sort"
        @click="assistant.sort = sort">
        {{ label }}<component :is="sort === 'rate' ? ArrowUp : ArrowDown" v-if="assistant.sort === sort" :size="14" aria-hidden="true" />
      </button>
    </div>
    <slot />
  </div>
</template>
