<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import type { LessonBlock, LessonCard, LessonDeck } from '../../api/review-lessons'

const props = defineProps<{
  blocks: { block: LessonBlock; cards: LessonCard[] }[]
  view: LessonDeck['view']
  selectedId: string | null
  focusItem?: string
  priorities: string[]
  onSelect(id: string, cardId: string): void
  onBatch(mode: 'all' | 'errors' | 'default' | 'toggle', id?: string): void
  onMove(view: LessonDeck['view'], blockId: string, cardId: string, anchorId: string | null, before: boolean): void

}>()

const dragId = ref<string | null>(null)
const outline = ref<HTMLElement | null>(null)
const loss = (rate: number | null) => rate === null ? '暂无成绩' : `失分 ${Math.round((1-rate)*100)}%`

function focusAdjacent(event: KeyboardEvent) {
  if (event.defaultPrevented || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return
  if (!(event.target instanceof HTMLElement) || !event.target.matches('.rl-card-label')) return
  if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return
  const buttons = [...(outline.value?.querySelectorAll<HTMLButtonElement>('.rl-card-label') ?? [])]
  const index = buttons.indexOf(event.target as HTMLButtonElement)
  event.preventDefault()
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
    index + (event.key === 'ArrowUp' ? -1 : 1)
  const id = buttons[next]?.closest<HTMLElement>('[data-cid]')?.dataset.cid
  if (id) {
    props.onSelect(buttons[next]!.dataset.item!, id)
    void nextTick(() => buttons[next]?.focus({ preventScroll: true }))
  }
}
watch([() => props.selectedId, () => props.focusItem, () => props.view], async () => {
  await nextTick()
  const selected = outline.value?.querySelector('.rl-card-sel')
  ;(selected?.querySelector('.rl-part-focus') ?? selected)?.scrollIntoView({ block: 'nearest' })
}, { immediate: true })

function dragstart(e: DragEvent, card: LessonCard) {
  dragId.value = card.id
  ;(e.currentTarget as HTMLElement).classList.add('is-drag-source')
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', card.id)
}
function dragover(e: DragEvent) {
  if (!dragId.value) return
  const main = e.currentTarget as HTMLElement
  main.querySelectorAll('.is-drop-before,.is-drop-after').forEach(r => r.classList.remove('is-drop-before', 'is-drop-after'))
  main.classList.remove('is-drop-end')
  const row = (e.target as HTMLElement).closest?.('.rl-card') as HTMLElement | null
  const rows = [...main.querySelectorAll<HTMLElement>('.rl-card')]
  if (row && row.dataset.cid !== dragId.value) {
    e.preventDefault()
    e.dataTransfer!.dropEffect = 'move'
    const rc = row.getBoundingClientRect()
    row.classList.add(e.clientY < rc.top + rc.height / 2 ? 'is-drop-before' : 'is-drop-after')
  } else if (!row) {
    const last = rows[rows.length - 1]
    if (last && e.clientY > last.getBoundingClientRect().bottom) {
      e.preventDefault()
      e.dataTransfer!.dropEffect = 'move'
      main.classList.add('is-drop-end')
    }
  }
}
function drop(e: DragEvent, block: LessonBlock) {
  if (!dragId.value) return
  const main = e.currentTarget as HTMLElement
  const row = (e.target as HTMLElement).closest?.('.rl-card') as HTMLElement | null
  const rows = [...main.querySelectorAll<HTMLElement>('.rl-card')]
  if (row && row.dataset.cid && row.dataset.cid !== dragId.value) {
    e.preventDefault()
    const rc = row.getBoundingClientRect()
    props.onMove(props.view, String(block.id), dragId.value, row.dataset.cid, e.clientY < rc.top + rc.height / 2)
  } else if (!row) {
    const last = rows[rows.length - 1]
    if (!(last && e.clientY > last.getBoundingClientRect().bottom)) return
    e.preventDefault()
    props.onMove(props.view, String(block.id), dragId.value, null, false)
  }
}
function dragend(e: DragEvent) {
  dragId.value = null
  const main = (e.currentTarget as HTMLElement).closest?.('.rl-main') as HTMLElement | null
  main?.querySelectorAll('.is-drag-source,.is-drop-before,.is-drop-after')
    .forEach(r => r.classList.remove('is-drag-source', 'is-drop-before', 'is-drop-after'))
  main?.classList.remove('is-drop-end')
}
</script>

<template>
  <aside ref="outline" class="rl-outline" aria-label="讲评选题" @keydown="focusAdjacent">
    <div class="rl-batchbar">
      <button @click="onBatch('all')">全选</button>
      <button title="得分率低于 75% 的题目" @click="onBatch('errors')">仅选高频错题</button>
      <button @click="onBatch('default')">恢复默认</button>
    </div>
    <div class="rl-scroll">
      <section v-for="{ block, cards } in blocks" :key="block.id" class="rl-main"
        @dragover="dragover" @drop="drop($event, block)">
        <h4>{{ block.title }}</h4>
        <div v-for="card in cards" :key="card.id" :data-cid="card.id" class="rl-card"
          :class="{ 'rl-card-sel': selectedId === card.id }" draggable="true"
          @dragstart="dragstart($event, card)" @dragend="dragend">
          <div v-for="item in card.items" :key="item.id" class="rl-row"
            :class="{ 'rl-part-focus': item.id === focusItem }">
            <input type="checkbox" :checked="item.teaching.included" :aria-label="'纳入 ' + item.id"
              @change="onBatch('toggle', item.id); onSelect(item.id, card.id)">
            <button class="rl-card-label" :data-item="item.id" :aria-pressed="item.id === focusItem"
              @click="onSelect(item.id, card.id)">
              <strong>{{ item.id.replace(/\(P(\d+)\)/, '($1)') }}</strong>
              <span v-if="priorities.includes(item.id) || item.studio?.focus" class="rl-key">重点</span>
              <span class="rl-part-rate">{{ loss(item.rate) }}</span>
              <small v-if="item.studio?.cause || item.topics?.length">{{ item.studio?.cause || item.topics?.[0]?.title }}</small>
            </button>
          </div>
        </div>
      </section>
    </div>
  </aside>
</template>
