<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { knowledgeLeafLabel, type QuestionBankFacets, type QuestionSkillIndex } from '../../api/question-bank'
import { TAG_DIMENSIONS, selectedSections, type TagDimensionKey, type TagSelection } from './question-tag-filters'
import AppButton from '../design-system/AppButton.vue'

const props = defineProps<{ index: QuestionSkillIndex; volumeLabel: string; facets: QuestionBankFacets | null; typeNames: ReadonlyMap<string, string>; selection: TagSelection; error: string }>()
const emit = defineEmits<{ toggle: [dimension: TagDimensionKey, value: string]; clear: [dimension: TagDimensionKey]; retry: [] }>()
const active = ref<TagDimensionKey>('typeKeys')
const expanded = reactive<Record<TagDimensionKey, boolean>>({ typeKeys: false, knowledgePoints: false, abilities: false, thoughts: false, methods: false, models: false, specialTypes: false, errorPatternCategories: false })
const search = reactive({ typeKeys: '', knowledgePoints: '' })
const needle = computed(() => active.value === 'typeKeys' || active.value === 'knowledgePoints' ? search[active.value].trim() : '')
const current = computed(() => TAG_DIMENSIONS.find(dimension => dimension.key === active.value) ?? TAG_DIMENSIONS[0])
const typeIndex = computed(() => new Map(props.index.types?.map(type => [type.value, type]) ?? []))
const selected = computed(() => props.selection[active.value])
const pickedSections = computed(() => selectedSections(props.index.chapters, props.selection.sections))
const open = computed(() => expanded[active.value] || Boolean(needle.value))

function label(value: string): string {
  if (active.value === 'typeKeys') return knowledgeLeafLabel(props.typeNames.get(value) || typeIndex.value.get(value)?.label || value).replace(/^题型[·：:]\s*/, '')
  return active.value === 'knowledgePoints' ? knowledgeLeafLabel(value) : value
}
function sectionFor(value: string): string {
  if (active.value === 'typeKeys') return typeIndex.value.get(value)?.section_id ?? ''
  if (active.value !== 'knowledgePoints') return ''
  const path = value.split(/[|｜/]/).map(part => part.trim()).filter(Boolean)
  const normalize = (text: string) => text.replace(/^第[一二三四五六七八九十百\d]+章\s*/, '').replace(/^\d+[.、\s]*/, '').replace(/\s/g, '')
  if (props.volumeLabel && path[0] !== props.volumeLabel) return ''
  const sectionName = normalize(path[path.length - 2] ?? '')
  const chapterName = normalize(path[path.length - 3] ?? '')
  for (const chapter of props.index.chapters) {
    if (chapterName !== normalize(chapter.label)) continue
    const section = chapter.sections.find(section => sectionName === normalize(section.label))
    if (section) return section.id
  }
  return ''
}
const rows = computed(() => {
  const source = props.facets?.[current.value.facet] ?? []
  const values = new Map(source.filter(item => item.count > 0 || selected.value.includes(item.value)).map(item => [item.value, item.count]))
  for (const value of selected.value) if (!values.has(value)) values.set(value, 0)
  return [...values].map(([value, count]) => ({ value, count, label: label(value), section: sectionFor(value) }))
    .filter(item => !needle.value || item.label.includes(needle.value) || item.value.includes(needle.value))
    .sort((left, right) => right.count - left.count || left.label.localeCompare(right.label, 'zh-CN'))
})
const groups = computed(() => {
  if (active.value !== 'typeKeys' && active.value !== 'knowledgePoints') return [{ id: '', label: '', chapter: '', rows: rows.value }]
  const result: { id: string; label: string; chapter: string; rows: typeof rows.value }[] = []
  const used = new Set<string>()
  for (const chapter of props.index.chapters) {
    for (const section of chapter.sections) {
      if (props.selection.sections.length && !needle.value && !pickedSections.value.has(section.id)) continue
      const items = rows.value.filter(item => item.section === section.id)
      if (items.length) {
        result.push({ id: section.id, label: section.label, chapter: chapter.label, rows: items })
        for (const item of items) used.add(item.value)
      }
    }
    if (!props.selection.sections.length || needle.value || props.selection.sections.includes(chapter.id)) {
      const items = rows.value.filter(item => item.section === chapter.id)
      if (items.length) {
        result.push({ id: chapter.id, label: '跨小节', chapter: chapter.label, rows: items })
        for (const item of items) used.add(item.value)
      }
    }
  }
  const others = rows.value.filter(item => item.section && !used.has(item.value))
  if (others.length) result.push({ id: 'other', label: '', chapter: '其他小节（本范围的题也涉及）', rows: others })
  const missing = rows.value.filter(item => !item.section)
  for (const item of missing) {
    const fullName = active.value === 'typeKeys' ? props.typeNames.get(item.value) || item.value : item.value
    const path = fullName.split(/[|｜/]/).map(part => part.trim()).filter(Boolean)
    const chapter = path.length >= 4 ? `${path[0]} · ${path[1]}` : '小节待核对'
    const section = path.length >= 4 ? path[path.length - 2]! : ''
    const id = `external:${chapter}:${section}`
    const existing = result.find(group => group.id === id)
    if (existing) existing.rows.push(item)
    else result.push({ id, label: section, chapter, rows: [item] })
  }
  return result
})
const previewLimit = 4
const canExpand = computed(() => groups.value.length > 1 || rows.value.length > previewLimit)
const visibleGroups = computed(() => open.value ? groups.value : groups.value.slice(0, 1).map(group => ({ ...group, rows: group.rows.slice(0, previewLimit) })))
const chapterGroups = computed(() => {
  const chapters: { label: string; sections: typeof visibleGroups.value }[] = []
  for (const group of visibleGroups.value) {
    const chapter = group.chapter
    const previous = chapters.find(item => item.label === chapter)
    if (previous) previous.sections.push(group)
    else chapters.push({ label: chapter, sections: [group] })
  }
  return chapters
})
</script>

<template>
  <div class="qb-tag-bar">
    <nav class="qb-dimension-tabs" aria-label="标签维度">
      <button v-for="dimension in TAG_DIMENSIONS" :key="dimension.key" type="button"
        :aria-pressed="active === dimension.key" @click="active = dimension.key">
        <span class="qb-dimension-label">{{ dimension.label }}</span>
        <sup v-if="selection[dimension.key].length">{{ selection[dimension.key].length }}</sup>
      </button>
    </nav>
    <div class="qb-tag-bar-tools">
      <button type="button" class="qb-filter-chip" :class="{ 'is-active': !selected.length }" :aria-pressed="!selected.length" :aria-label="`不限${current.label}`" @click="emit('clear', active)">全部</button>
      <small>{{ selection.sections.length ? '所选章节涉及的标签' : '可在左侧选择章节' }}</small>
      <input v-if="active === 'typeKeys' || active === 'knowledgePoints'" v-model="search[active]" class="app-input" type="search" :aria-label="`搜${current.label}`" :placeholder="`搜${current.label}`">
    </div>
    <small v-if="active === 'errorPatternCategories'" class="qb-tag-hint">按已确认典型错法的错误大类统计</small>
    <div v-if="error" class="qb-count-error" role="status">题数暂时无法读取 <AppButton variant="secondary" size="small" @click="emit('retry')">重试</AppButton></div>
    <div v-else class="qb-tag-groups" :class="{ 'is-expanded': open }" :aria-label="`${current.label}标签`">
      <section v-for="chapter in chapterGroups" :key="chapter.label" class="qb-tag-chapter">
        <h3 v-if="chapter.label" class="qb-tag-chapter-title">{{ chapter.label }}</h3>
        <div v-for="group in chapter.sections" :key="group.id" class="qb-tag-section" :class="{ 'has-label': group.label }">
          <span v-if="group.label" class="qb-tag-section-label">{{ group.label }}</span>
          <div class="qb-tag-section-items">
            <button v-for="item in group.rows" :key="item.value" type="button" class="qb-filter-chip" :class="{ 'is-active': selected.includes(item.value) }" :title="typeNames.get(item.value) || item.value" :aria-pressed="selected.includes(item.value)" :data-tag-value="item.value" @click="emit('toggle', active, item.value)">{{ item.label }} <small>{{ item.count }}</small></button>
          </div>
        </div>
      </section>
      <p v-if="!rows.length" class="qb-help">{{ facets ? '这个范围暂无可用标签。' : '正在读取题数…' }}</p>
    </div>
    <AppButton v-if="!error && !needle && (canExpand || open)" variant="disclosure" size="small" class="qb-tag-expand" :aria-expanded="open" @click="expanded[active] = !expanded[active]">{{ open ? '收起' : `展开全部 ${rows.length} 项` }}</AppButton>
  </div>
</template>
