<script setup lang="ts">
import { reactive } from 'vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import type { LessonCard, LessonErrorCard, LessonItem } from '../../api/review-lessons'

const props = defineProps<{
  card: LessonCard | null
  onErrorIncluded(itemId: string, errorId: string, value: boolean): void
  onDefaultSample(itemId: string, errorId: string, key: string): void
  onFocus(itemId: string, errorId: string, sample: { key: string; label: string; crop: string | null }): void
  onRemoveAdded(itemId: string, errorId: string): void
  onAddPool(itemId: string, stepId: string, key: string): void
}>()

const KIND = { choice: '选择题', single_choice: '选择题', multi_choice: '选择题', multiple_choice: '选择题',
  fill_blank: '填空题', direct_answer: '填空题', judgement: '填空题', true_false: '填空题' } as Record<string, string>
const kindName = (k: string) => KIND[k] ?? '解答题'
const poolUi = reactive<Record<string, { band: 'all' | 'zero' | 'part'; page: number; step: string }>>({})
function ui(item: LessonItem) {
  return poolUi[item.id] ??= { band: 'all', page: 0, step: item.parts.flatMap(p => p.steps)[0]?.id ?? '' }
}
const PAGE = 12
function poolPage(item: LessonItem) {
  const u = ui(item)
  const filtered = item.crop_pool.filter(s => u.band === 'all' || s.band === u.band)
  return { rows: filtered.slice(u.page * PAGE, u.page * PAGE + PAGE), total: filtered.length }
}
const allSteps = (item: LessonItem) => item.parts.flatMap(p => p.steps)
const strip = (h: string) => h.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim()
const stepHead = (item: LessonItem, s: LessonItem['parts'][number]['steps'][number]) => {
  const t = s.title || strip(s.task_html || s.hint_html || s.prompt_html || '')
  return `第 ${allSteps(item).indexOf(s) + 1} 步` + (t ? ` · ${t.slice(0, 40)}` : '')
}
const countText = (e: LessonErrorCard) => e.count == null ? '' : `${e.count} 人${e.denominator ? `/${e.denominator} 人失分` : ''}`
const stepErrors = (item: LessonItem) =>
  item.parts.flatMap(p => p.steps.map(s => ({ step: s, errors: s.errors })))
</script>

<template>
  <div class="rl-materials">
    <p v-if="!card" class="review-lesson__muted">在大纲中选择一张题卡。</p>
    <template v-else>
      <p v-if="card.tier === '略讲'" class="rl-note">略讲：课堂只出现答案分布、已勾选错因卡中人数最多的 2 张（无真实错解时用预测卡）、完整答案和方法要点。</p>
      <section v-for="item in card.items" :key="item.id" class="rl-mat-item">
        <h4>第 {{ item.label }} 题 · {{ kindName(item.kind) }}</h4>
        <p v-if="item.blank_line.blank || item.blank_line.review" class="review-lesson__muted">
          空白或无法辨认 {{ item.blank_line.blank }} 人；待核对 {{ item.blank_line.review }} 人</p>
        <div v-for="group in stepErrors(item)" :key="group.step.id" class="rl-mat-step">
          <div class="rl-mat-stephead">{{ stepHead(item, group.step) }}</div>
          <article v-for="ec in group.errors" :key="ec.id" class="rl-ecard">
            <div class="review-lesson__row">
              <TCheckbox :checked="ec.included" @change="checked => props.onErrorIncluded(item.id, ec.id, checked)">纳入</TCheckbox>
              <span class="rl-chip">{{ ec.source }}</span>
              <span v-if="ec.predicted" class="rl-chip rl-chip-pred">预测</span>
              <span v-if="ec.added" class="rl-chip">已加入</span>
              <span class="rl-count">{{ countText(ec) }}</span>
              <span class="review-lesson__spacer" />
              <AppButton class="is-danger" v-if="ec.added" size="small" variant="ghost" @click="props.onRemoveAdded(item.id, ec.id)">移除</AppButton>
            </div>
            <p class="rl-ecard-title">{{ ec.title }}</p>
            <ul v-if="ec.details.length" class="rl-detail"><li v-for="(d, i) in ec.details.slice(0, 3)" :key="i">{{ d }}</li></ul>
            <div v-if="ec.samples.length" class="rl-thumbs">
              <button v-for="s in ec.samples.slice(0, 6)" :key="s.key" type="button" class="rl-thumb"
                :class="{ 'rl-thumb-sel': ec.samples[0]?.key === s.key }" :title="`设为默认样本 · ${s.label}`"
                @click="props.onDefaultSample(item.id, ec.id, s.key)">
                <img v-if="s.crop" :src="s.crop" :alt="s.label"><span>{{ s.label }} · {{ s.score }}/{{ s.max }}</span>
              </button>
            </div>
            <AppButton v-if="ec.samples[0]?.crop" size="small" variant="secondary"
              @click="props.onFocus(item.id, ec.id, ec.samples[0])">
              {{ ec.focus ? '聚焦框已设 · 重设' : '设聚焦框' }}</AppButton>
          </article>
          <p v-if="!group.errors.length" class="review-lesson__muted">本步没有错因卡。</p>
        </div>
        <div v-if="item.errors_unplaced.length" class="rl-mat-step">
          <div class="rl-mat-stephead">整题层面</div>
          <article v-for="ec in item.errors_unplaced" :key="ec.id" class="rl-ecard">
            <div class="review-lesson__row">
              <TCheckbox :checked="ec.included" @change="checked => props.onErrorIncluded(item.id, ec.id, checked)">纳入</TCheckbox>
              <span class="rl-chip">{{ ec.source }}</span>
              <span v-if="ec.predicted" class="rl-chip rl-chip-pred">预测</span>
              <span class="rl-count">{{ countText(ec) }}</span>
            </div>
            <p class="rl-ecard-title">{{ ec.title }}</p>
            <ul v-if="ec.details.length" class="rl-detail"><li v-for="(d, i) in ec.details.slice(0, 3)" :key="i">{{ d }}</li></ul>
            <div v-if="ec.samples.length" class="rl-thumbs">
              <button v-for="s in ec.samples.slice(0, 6)" :key="s.key" type="button" class="rl-thumb"
                :class="{ 'rl-thumb-sel': ec.samples[0]?.key === s.key }" :title="`设为默认样本 · ${s.label}`"
                @click="props.onDefaultSample(item.id, ec.id, s.key)">
                <img v-if="s.crop" :src="s.crop" :alt="s.label"><span>{{ s.label }} · {{ s.score }}/{{ s.max }}</span>
              </button>
            </div>
            <AppButton v-if="ec.samples[0]?.crop" size="small" variant="secondary"
              @click="props.onFocus(item.id, ec.id, ec.samples[0])">
              {{ ec.focus ? '聚焦框已设 · 重设' : '设聚焦框' }}</AppButton>
          </article>
        </div>
        <div v-if="item.crop_pool.length" class="rl-pool">
          <div class="review-lesson__row">
            <strong>原卷素材池</strong>
            <select :value="ui(item).band" @change="ui(item).band = ($event.target as HTMLSelectElement).value as 'all'">
              <option value="all">全部</option><option value="zero">0 分</option><option value="part">部分得分</option>
            </select>
            <select :value="ui(item).step" @change="ui(item).step = ($event.target as HTMLSelectElement).value">
              <option v-for="s in allSteps(item)" :key="s.id" :value="s.id">加入第 {{ allSteps(item).indexOf(s) + 1 }} 步</option>
            </select>
          </div>
          <div class="rl-thumbs">
            <button v-for="s in poolPage(item).rows" :key="s.key" type="button" class="rl-thumb"
              :title="`加入所选步骤 · ${s.label}`" @click="props.onAddPool(item.id, ui(item).step, s.key)">
              <img :src="s.crop ?? undefined" :alt="s.label"><span>{{ s.label }} · {{ s.score }}/{{ s.max }}</span>
            </button>
          </div>
          <div class="review-lesson__row rl-pager">
            <AppIconButton size="small" label="上一页" variant="secondary" :disabled="ui(item).page === 0" @click="ui(item).page -= 1"><ChevronLeft :size="15" aria-hidden="true" /></AppIconButton>
            <span>{{ ui(item).page + 1 }} / {{ Math.max(1, Math.ceil(poolPage(item).total / PAGE)) }} 页 · {{ poolPage(item).total }} 份</span>
            <AppIconButton size="small" label="下一页" variant="secondary" :disabled="(ui(item).page + 1) * PAGE >= poolPage(item).total" @click="ui(item).page += 1"><ChevronRight :size="15" aria-hidden="true" /></AppIconButton>
          </div>
        </div>
      </section>
      <p class="review-lesson__muted">一名学生可能同时属于多张错因卡，人数不可相加。</p>
    </template>
  </div>
</template>
