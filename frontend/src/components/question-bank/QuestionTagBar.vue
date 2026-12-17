<script setup lang="ts">
import { onClickOutside, useResizeObserver } from '@vueuse/core'
import { computed, reactive, ref, useId, watch } from 'vue'
import { knowledgeLeafLabel, type QuestionBankFacets, type QuestionSkillIndex } from '../../api/question-bank'
import { TAG_DIMENSIONS, selectedSections, type TagDimensionKey, type TagSelection } from './question-tag-filters'
import AppButton from '../design-system/AppButton.vue'
import { moveChoice } from './question-navigation'

const props = defineProps<{ index: QuestionSkillIndex; volumeLabel: string; facets: QuestionBankFacets | null; typeNames: ReadonlyMap<string, string>; selection: TagSelection; error: string }>()
const emit = defineEmits<{ toggle: [dimension: TagDimensionKey, value: string]; clear: [dimension: TagDimensionKey]; retry: [] }>()
const active = defineModel<TagDimensionKey>('active', { required: true })
const expanded = ref(false)
const tagBar = ref<HTMLElement | null>(null)
const tagViewport = ref<HTMLElement | null>(null)
const tagList = ref<HTMLElement | null>(null)
const tagContent = ref<HTMLElement | null>(null)
const expandButton = ref<InstanceType<typeof AppButton> | null>(null)
const tagListId = useId()
const search = reactive({ typeKeys: '', knowledgePoints: '' })
const searchInput = ref<HTMLInputElement | null>(null)
function clearSearch() {
  if (active.value === 'typeKeys' || active.value === 'knowledgePoints') search[active.value] = ''
  searchInput.value?.focus()
}
const groupBySection = computed(() => active.value === 'typeKeys' || active.value === 'knowledgePoints')
const needle = computed(() => active.value === 'typeKeys' || active.value === 'knowledgePoints' ? search[active.value].trim() : '')
const current = computed(() => TAG_DIMENSIONS.find(dimension => dimension.key === active.value) ?? TAG_DIMENSIONS[0])
const typeIndex = computed(() => new Map(props.index.types?.map(type => [type.value, type]) ?? []))
const selected = computed(() => props.selection[active.value])
const pickedSections = computed(() => selectedSections(props.index.chapters, props.selection.sections))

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
  if (!groupBySection.value) return [{ id: '', label: '', chapter: '', rows: rows.value }]
  // 每个标签只归入一次，展开目录时不为每个小节重复遍历全部标签。
  const bySection = new Map<string, typeof rows.value>()
  for (const item of rows.value) {
    const section = bySection.get(item.section)
    if (section) section.push(item)
    else bySection.set(item.section, [item])
  }
  const result: { id: string; label: string; chapter: string; rows: typeof rows.value }[] = []
  const used = new Set<string>()
  for (const chapter of props.index.chapters) {
    for (const section of chapter.sections) {
      if (props.selection.sections.length && !needle.value && !pickedSections.value.has(section.id)) continue
      const items = bySection.get(section.id) ?? []
      if (items.length) {
        result.push({ id: section.id, label: section.label, chapter: chapter.label, rows: items })
        for (const item of items) used.add(item.value)
      }
    }
    if (!props.selection.sections.length || needle.value || props.selection.sections.includes(chapter.id)) {
      const items = bySection.get(chapter.id) ?? []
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
const overflowing = ref(false)
useResizeObserver([tagViewport, tagContent], () => {
  const viewport = tagViewport.value
  const content = tagContent.value
  overflowing.value = Boolean(viewport && content && content.offsetHeight > viewport.clientHeight)
})
const canExpand = computed(() => !props.error && rows.value.length > 0 && (overflowing.value || groups.value.length > 1))
const open = computed(() => expanded.value && canExpand.value)
const visibleGroups = computed(() => open.value ? groups.value : groups.value.slice(0, 1))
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

function closeList() {
  expanded.value = false
}
onClickOutside(tagBar, closeList)
watch([active, needle, canExpand], () => {
  closeList()
  if (tagList.value) tagList.value.scrollTop = 0
})
function closeListOnEscape(event: KeyboardEvent) {
  if (!open.value) return
  event.preventDefault()
  closeList()
  expandButton.value?.focus()
}
function closeListOnBlur(event: FocusEvent) {
  if (event.relatedTarget instanceof Node && !tagBar.value?.contains(event.relatedTarget)) closeList()
}
</script>

<template>
  <div ref="tagBar" class="qb-tag-bar" @keydown.esc="closeListOnEscape" @focusout="closeListOnBlur">
    <nav class="qb-dimension-tabs" aria-label="标签维度" @keydown="moveChoice($event, 'horizontal')">
      <button v-for="dimension in TAG_DIMENSIONS" :key="dimension.key" type="button"
        :aria-pressed="active === dimension.key" @click="active = dimension.key">
        <span class="qb-dimension-label">{{ dimension.label }}</span>
        <sup v-if="selection[dimension.key].length">{{ selection[dimension.key].length }}</sup>
      </button>
    </nav>
    <div class="qb-tag-bar-tools">
      <button type="button" class="qb-filter-chip" :class="{ 'is-active': !selected.length }" :aria-pressed="!selected.length" :aria-label="`不限${current.label}`" @click="emit('clear', active)">全部</button>
      <small v-if="active === 'errorPatternCategories'">按已确认典型错法的错误大类统计</small>
      <small v-else>{{ selection.sections.length ? '所选章节涉及的标签' : '可在左侧选择章节' }}</small>
      <div v-if="groupBySection || canExpand" class="qb-tag-bar-actions">
        <input v-if="active === 'typeKeys' || active === 'knowledgePoints'" ref="searchInput" v-model="search[active]" class="app-input" type="search" :aria-label="`搜${current.label}`" :placeholder="`搜${current.label}`">
        <AppButton v-if="canExpand" ref="expandButton" variant="disclosure" size="small" class="qb-tag-expand"
          :aria-controls="tagListId" :aria-expanded="open" @click="expanded = !expanded">{{ open ? '收起' : `展开全部 ${rows.length} 项` }}</AppButton>
      </div>
    </div>
    <div ref="tagViewport" class="qb-tag-viewport">
      <div v-if="error" class="qb-count-error" role="status">题数暂时无法读取 <AppButton variant="secondary" size="small" @click="emit('retry')">重试</AppButton></div>
      <div v-else :id="tagListId" ref="tagList" class="qb-tag-groups" :class="{ 'is-expanded': open }" role="group" :aria-label="`${current.label}标签`">
        <div ref="tagContent" class="qb-tag-content">
          <TransitionGroup name="fx-disclosure">
            <section v-for="chapter in chapterGroups" :key="chapter.label" class="qb-tag-chapter" :class="{ 'is-preview': !open && chapter.label }">
              <h3 v-if="chapter.label" class="qb-tag-chapter-title" :title="chapter.label">{{ chapter.label }}</h3>
              <div v-for="group in chapter.sections" :key="group.id" class="qb-tag-section" :class="{ 'has-label': group.label }">
                <span v-if="group.label" class="qb-tag-section-label" :title="group.label">{{ group.label }}</span>
                <div class="qb-tag-section-items">
                  <button v-for="item in group.rows" :key="item.value" type="button" class="qb-filter-chip" :class="{ 'is-active': selected.includes(item.value) }" :title="typeNames.get(item.value) || item.value" :aria-pressed="selected.includes(item.value)" :data-tag-value="item.value" @click="emit('toggle', active, item.value)">{{ item.label }} <small>{{ item.count }}</small></button>
                </div>
              </div>
            </section>
          </TransitionGroup>
          <div v-if="!rows.length" class="qb-help" role="status">
            <template v-if="!facets">正在读取题数…</template>
            <template v-else-if="needle">没有匹配的{{ current.label }}<AppButton variant="ghost" size="small" @click="clearSearch">清空搜索</AppButton></template>
            <template v-else>当前范围没有{{ current.label }}标签</template>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
