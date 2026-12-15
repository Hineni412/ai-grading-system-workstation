<script setup lang="ts">
import { computed } from 'vue'
import { ChevronDown } from '@lucide/vue'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import type { AssemblyDraftMode } from '../../api/assembly'
import { useAssemblyAssistantStore } from '../../stores/assembly-assistant'
import AppButton from '../design-system/AppButton.vue'
import AssemblyPopover from './AssemblyPopover.vue'
import { draftLimit, draftModes } from './assembly-coverage'

const props = defineProps<{
  ceiling: number
  remaining: number
  targets: number
  busy: boolean
  canDraft: boolean
  hint: string
}>()
const emit = defineEmits<{ generate: [] }>()
const active = defineModel<string>({ required: true })
const assistant = useAssemblyAssistantStore()
const current = computed(() => draftModes.find(([mode]) => mode === assistant.draftMode)?.[1])
const auto = computed(() => assistant.draftMode === 'stretch' || props.ceiling <= 5)
const descriptions: Record<AssemblyDraftMode, string> = {
  consolidate: '先覆盖更多学生，兼顾失分步骤和可能会做却失分的学生。',
  reduce_loss: '优先选可能会做却失分的学生最集中的题。',
  stretch: '面向中上与培优层，优先选 4.5 级及以上的题。',
}

function choose(mode: AssemblyDraftMode) {
  assistant.draftMode = mode
  assistant.useGlobalLimit = false
}

function generate() {
  if (!props.canDraft || props.busy) return
  active.value = ''
  emit('generate')
}
</script>

<template>
  <div class="ca-draft-split">
    <AppButton variant="primary" size="small" :loading="busy" loading-label="正在起草"
      :disabled="!canDraft" :title="hint" @click="generate">快速起草 · {{ current }}</AppButton>
    <AssemblyPopover v-model="active" name="draft" trigger-class="ca-draft-toggle" label="快速起草设置" :disabled="busy">
      <template #trigger><ChevronDown :size="15" aria-hidden="true" /></template>
      <h3>快速起草</h3>
      <div class="ca-modes" role="radiogroup" aria-label="快速起草模式">
        <label v-for="[mode, label] in draftModes" :key="mode" class="ca-mode">
          <input type="radio" name="assembly-draft-mode" :checked="mode === assistant.draftMode"
            :disabled="busy" @change="choose(mode)" />
          <b>{{ label }}</b>
          <span>上限 {{ draftLimit(mode, ceiling, mode === assistant.draftMode && assistant.useGlobalLimit) }} 级</span>
          <p>{{ descriptions[mode] }}</p>
        </label>
      </div>
      <div>
        <TCheckbox :checked="auto || assistant.useGlobalLimit" :disabled="auto || busy"
          @change="value => assistant.useGlobalLimit = Boolean(value)">沿用全局难度上限（{{ ceiling }} 级）</TCheckbox>
        <p v-if="auto">{{ assistant.draftMode === 'stretch' ? '分层提升' : '全局上限不超过 5 级，起草时' }}自动沿用全局上限。</p>
      </div>
      <p>按当前可见的 {{ targets }} 个失分目标起草，已有题目保留。</p>
      <p v-if="!canDraft && !busy" role="status">{{ hint }}</p>
      <AppButton variant="primary" block :disabled="!canDraft" :title="hint" :loading="busy" loading-label="正在起草"
        @click="generate">生成草稿（还可补 {{ Math.max(0, remaining) }} 题）</AppButton>
    </AssemblyPopover>
  </div>
</template>
