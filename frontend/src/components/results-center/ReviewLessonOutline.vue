<script setup lang="ts">
import { reactive } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import type { LessonBlock, LessonCard, LessonDeck } from '../../api/review-lessons'

const props = defineProps<{
  deck: LessonDeck; selectedId: string | null
  onSelect(type: 'block' | 'card', id: string): void
  onCycleTier(cardId: string): void
  onArrange(cardId: string, value: boolean): void
  onBatch(tier: '精讲' | '略讲'): void
  onMove(view: 'chapter' | 'paper', blockId: string, cardId: string, anchorId: string | null, before: boolean): void
  onPart(itemId: string, partKey: string, value: boolean): void
}>()

const ui = reactive({ folds: {} as Record<string, boolean>, dragId: null as string | null })
const pct = (r: number | null) => r == null ? '—' : Math.round(r * 100) + '%'
const cards = () => Object.values(props.deck.cards)
const tierStat = (t: string) => {
  const all = cards().filter(c => c.tier === t)
  return { n: all.filter(c => c.arranged).length, total: all.length }
}
const skipCards = (block: LessonBlock) =>
  block.cards.map(id => props.deck.cards[id]).filter((c): c is LessonCard => !!c && c.tier === '不讲')
const mainCards = (block: LessonBlock) =>
  block.cards.map(id => props.deck.cards[id]).filter((c): c is LessonCard => !!c && c.tier !== '不讲')
const partCount = (c: LessonCard) => c.items.reduce((n, i) => n + i.parts.length, 0)

function dragstart(e: DragEvent, card: LessonCard) {
  ui.dragId = card.id
  ;(e.currentTarget as HTMLElement).classList.add('is-drag-source')
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', card.id)
}
function dragover(e: DragEvent) {
  if (!ui.dragId) return
  const main = e.currentTarget as HTMLElement
  main.querySelectorAll('.is-drop-before,.is-drop-after').forEach(r => r.classList.remove('is-drop-before', 'is-drop-after'))
  main.classList.remove('is-drop-end')
  const row = (e.target as HTMLElement).closest?.('.rl-card') as HTMLElement | null
  const rows = [...main.querySelectorAll<HTMLElement>('.rl-card')]
  if (row && row.dataset.cid !== ui.dragId) {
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
  if (!ui.dragId) return
  const main = e.currentTarget as HTMLElement
  const row = (e.target as HTMLElement).closest?.('.rl-card') as HTMLElement | null
  const rows = [...main.querySelectorAll<HTMLElement>('.rl-card')]
  if (row && row.dataset.cid && row.dataset.cid !== ui.dragId) {
    e.preventDefault()
    const rc = row.getBoundingClientRect()
    props.onMove(props.deck.view, String(block.id), ui.dragId, row.dataset.cid, e.clientY < rc.top + rc.height / 2)
  } else if (!row) {
    const last = rows[rows.length - 1]
    if (!(last && e.clientY > last.getBoundingClientRect().bottom)) return
    e.preventDefault()
    props.onMove(props.deck.view, String(block.id), ui.dragId, null, false)
  }
}
function dragend(e: DragEvent) {
  ui.dragId = null
  const main = (e.currentTarget as HTMLElement).closest?.('.rl-main') as HTMLElement | null
  main?.querySelectorAll('.is-drag-source,.is-drop-before,.is-drop-after')
    .forEach(r => r.classList.remove('is-drag-source', 'is-drop-before', 'is-drop-after'))
  main?.classList.remove('is-drop-end')
}
</script>

<template>
  <div class="rl-outline">
    <div class="rl-batchbar">
      <TCheckbox v-for="t in (['精讲', '略讲'] as const)" :key="t" class="rl-batch"
        :checked="tierStat(t).n > 0 && tierStat(t).n === tierStat(t).total"
        :indeterminate="tierStat(t).n > 0 && tierStat(t).n < tierStat(t).total"
        :disabled="!tierStat(t).total" @change="props.onBatch(t)">
        {{ t }} 已选 {{ tierStat(t).n }}/{{ tierStat(t).total }}
      </TCheckbox>
      <span class="rl-batch rl-batch-mute">不讲 {{ tierStat('不讲').total }} 题 · 默认不选</span>
    </div>
    <div v-for="block in deck.views[deck.view]" :key="block.id" class="rl-block">
      <button type="button" class="rl-block-head app-text-action" @click="props.onSelect('block', String(block.id))">
        {{ block.title }}<span class="rl-block-rate">{{ pct(block.rate) }}</span>
      </button>
      <div class="rl-main" @dragover="dragover" @drop="drop($event, block)">
        <div v-for="card in mainCards(block)" :key="card.id" class="rl-card"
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
          <div v-if="card.links.length || partCount(card) > 1" class="rl-card-body">
            <div v-if="card.links.length" class="rl-link" :title="card.links.join('\n')">{{ card.links.join('；') }}</div>
            <template v-if="partCount(card) > 1">
              <template v-for="item in card.items" :key="item.id">
                <TCheckbox v-for="part in item.parts" :key="part.key" class="rl-part"
                  :checked="part.included"
                  @change="checked => props.onPart(item.id, part.key, checked)">
                  包含{{ part.label ? ' ' + part.label : '该问' }}（{{ part.steps.length }} 步）
                  <span class="rl-part-rate">{{ pct(item.rate) }}</span>
                </TCheckbox>
              </template>
            </template>
          </div>
        </div>
      </div>
      <template v-if="skipCards(block).length">
        <button :aria-expanded="Boolean(ui.folds[block.id])" type="button" class="rl-fold app-disclosure app-disclosure--caret"
          @click="ui.folds[block.id] = !ui.folds[block.id]">
          不讲 · {{ skipCards(block).length }} 题（小问得分率 ≥60%）
        </button>
        <Transition name="fx-disclosure">
          <div v-if="ui.folds[block.id]" class="rl-fold-list">
            <div v-for="card in skipCards(block)" :key="card.id" class="rl-card rl-card-fold"
              :class="{ 'rl-card-sel': selectedId === card.id, 'rl-card-off': !card.arranged }">
              <div class="rl-card-head">
                <TCheckbox :checked="card.arranged" title="安排进讲评" :aria-label="`安排第 ${card.label} 题进讲评`"
                  @change="checked => props.onArrange(card.id, checked)" />
                <button type="button" class="rl-card-label app-text-action" @click="props.onSelect('card', card.id)">第 {{ card.label }} 题</button>
                <button type="button" class="rl-tier" :class="'rl-tier-' + card.tier"
                  title="点击切换讲法" @click="props.onCycleTier(card.id)">{{ card.tier }}</button>
                <span class="rl-card-rate">{{ pct(card.rate) }}</span>
                <span class="rl-card-nf">未满分 {{ card.not_full }}</span>
              </div>
            </div>
          </div>
        </Transition>
      </template>
    </div>
  </div>
</template>
