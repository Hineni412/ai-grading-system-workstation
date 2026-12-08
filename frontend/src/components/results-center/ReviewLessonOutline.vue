<script setup lang="ts">
import { computed, ref } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import type { LessonBlock, LessonCard, LessonDeck } from '../../api/review-lessons'

const props = defineProps<{
  blocks: { block: LessonBlock; cards: LessonCard[] }[]
  view: LessonDeck['view']
  selectedId: string | null
  onSelect(type: 'block' | 'card', id: string): void
  onCycleTier(cardId: string): void
  onArrange(cardId: string, value: boolean): void
  onBatch(tier: '精讲' | '略讲'): void
  onMove(view: LessonDeck['view'], blockId: string, cardId: string, anchorId: string | null, before: boolean): void
  onPart(itemId: string, partKey: string, value: boolean): void
}>()

const dragId = ref<string | null>(null)
const showSkipped = ref(false)
const pct = (r: number | null) => r == null ? '—' : Math.round(r * 100) + '%'
const outlineCards = computed(() => props.blocks.flatMap(({ cards }) => cards))
const skippedCount = computed(() => outlineCards.value.filter(card => card.tier === '不讲').length)
const visibleBlocks = computed(() => props.blocks.flatMap(({ block, cards }) => {
  const visible = cards.filter(card => showSkipped.value || card.tier !== '不讲' || card.id === props.selectedId)
  return visible.length ? [{ block, cards: visible }] : []
}))
const tierStat = (t: '精讲' | '略讲') => {
  const all = outlineCards.value.filter(c => c.tier === t)
  return { n: all.filter(c => c.arranged).length, total: all.length }
}
const partCount = (c: LessonCard) => c.items.reduce((n, i) => n + i.parts.length, 0)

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
  <div v-if="blocks.length" class="rl-outline">
    <div class="rl-batchbar">
      <TCheckbox v-for="t in (['精讲', '略讲'] as const)" :key="t" class="rl-batch"
        :checked="tierStat(t).n > 0 && tierStat(t).n === tierStat(t).total"
        :indeterminate="tierStat(t).n > 0 && tierStat(t).n < tierStat(t).total"
        :disabled="!tierStat(t).total" @change="props.onBatch(t)">
        {{ t }} 已选 {{ tierStat(t).n }}/{{ tierStat(t).total }}
      </TCheckbox>
      <button v-if="skippedCount" type="button" class="app-text-action rl-skipped" :aria-pressed="showSkipped"
        @click="showSkipped = !showSkipped">{{ showSkipped ? '收起不讲题' : '显示不讲题' }}（{{ skippedCount }}）</button>
    </div>
    <div v-for="{ block, cards } in visibleBlocks" :key="block.id" class="rl-block">
      <button type="button" class="rl-block-head app-text-action" @click="props.onSelect('block', String(block.id))">
        {{ block.title }}<span class="rl-block-rate">{{ pct(block.rate) }}</span>
      </button>
      <div class="rl-main" @dragover="dragover" @drop="drop($event, block)">
        <div v-for="(card, index) in cards" :key="card.id" class="rl-card"
          :class="{ 'rl-card-sel': selectedId === card.id, 'rl-card-off': !card.arranged }"
          draggable="true" :data-cid="card.id" @dragstart="dragstart($event, card)" @dragend="dragend">
          <div class="rl-card-head">
            <span class="rl-grip">⋮⋮</span>
            <TCheckbox :checked="card.arranged" title="安排进讲评" :aria-label="`安排第 ${card.label} 题进讲评`"
              @change="checked => props.onArrange(card.id, checked)" />
            <button type="button" class="rl-card-label app-text-action" @click="props.onSelect('card', card.id)">第 {{ card.label }} 题</button>
            <button type="button" class="rl-tier" :class="'rl-tier-' + card.tier"
              :title="card.tier_estimated ? '参考分档（无得分率），点击切换' : '点击切换讲法'"
              @click="props.onCycleTier(card.id)">{{ card.tier }}</button>
            <span class="rl-card-rate">{{ pct(card.rate) }}</span>
            <span class="rl-card-nf">未满分 {{ card.not_full }}</span>
          </div>
          <div v-if="selectedId === card.id || partCount(card) > 1" class="rl-card-body">
            <template v-if="partCount(card) > 1">
              <template v-for="item in card.items" :key="item.id">
                <TCheckbox v-for="part in item.parts" :key="part.key" class="rl-part"
                  :checked="part.included"
                  @change="checked => props.onPart(item.id, part.key, checked)">
                  包含{{ part.label ? ' ' + part.label : '该问' }}
                  <span class="rl-part-rate">{{ pct(item.rate) }}</span>
                </TCheckbox>
              </template>
            </template>
            <div v-if="selectedId === card.id && cards.length > 1" class="rl-order">
              <button type="button" class="app-text-action" :disabled="index === 0"
                @click="props.onMove(view, block.id, card.id, cards[index - 1]?.id ?? null, true)">上移</button>
              <button type="button" class="app-text-action" :disabled="index === cards.length - 1"
                @click="props.onMove(view, block.id, card.id, cards[index + 1]?.id ?? null, false)">下移</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
