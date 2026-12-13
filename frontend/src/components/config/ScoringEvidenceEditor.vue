<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Checkbox as TCheckbox, Option as TOption, Radio as TRadio, RadioGroup as TRadioGroup } from 'tdesign-vue-next'
import AppSelect from '../design-system/AppSelect.vue'
import { vSelectInput } from '../../lib/utils'
import type { EvidenceDraft } from './scoring-evidence-draft'

const model = defineModel<EvidenceDraft>({ required: true })
const emit = defineEmits<{ change: [] }>()
defineProps<{ disabled: boolean; dependencies: { id: string; label: string }[] }>()
const skills = computed(() => model.value.linkChoices.filter(choice => choice.key.startsWith('sk_')
  && choice.options.some(option => option.role === 'direct')))

const lines = ref({ equivalent_rules: '', counterexamples: '' })
watch(model, draft => {
  lines.value = { equivalent_rules: draft.equivalent_rules.join('\n'), counterexamples: draft.counterexamples.join('\n') }
}, { immediate: true })

function updateLines(field: 'equivalent_rules' | 'counterexamples', event: Event): void {
  if (event.target instanceof HTMLTextAreaElement) {
    lines.value[field] = event.target.value
    model.value[field] = event.target.value.split('\n').map(line => line.trim()).filter(Boolean)
  }
}

function toggleDependency(id: string, checked: boolean): void {
  model.value.depends_on = checked ? [...model.value.depends_on, id] : model.value.depends_on.filter(key => key !== id)
  emit('change')
}
</script>

<template>
  <div class="scoring-evidence">
    <p class="scoring-evidence__note">这些内容会同步到题库。合并后要完成全部要求才算达成，分值只用于本场考试。</p>
    <div v-for="choice in model.linkChoices.filter(item => item.options.length > 1)"
      :key="choice.key" class="scoring-evidence__conflict" role="group" :aria-label="`${choice.name} 关联冲突`">
      <strong>{{ choice.name }} 的关联不同，请选择保留方式</strong>
      <TRadioGroup :value="choice.selected ?? undefined" :disabled="disabled"
        @change="value => { if (typeof value === 'number') { choice.selected = value; emit('change') } }">
        <TRadio v-for="(option, index) in choice.options" :key="index" :value="index" class="scoring-evidence__option">
          {{ option.role === 'direct' ? '直接关联' : '前置关联' }} · 统计权重 {{ option.weight }}
        </TRadio>
      </TRadioGroup>
    </div>
    <fieldset v-if="skills.length > 1" class="scoring-evidence__conflict">
      <legend>这些步骤关联不同关键步骤，请选择一个</legend>
      <TRadioGroup :value="model.skillChoice ?? undefined" :disabled="disabled"
        @change="value => { if (typeof value === 'string') { model.skillChoice = value; emit('change') } }">
        <TRadio v-for="skill in skills" :key="skill.key" :value="skill.key" class="scoring-evidence__option">{{ skill.name }}</TRadio>
        <TRadio value="" class="scoring-evidence__option">暂不关联关键步骤，保存后到题库待处理补齐</TRadio>
      </TRadioGroup>
    </fieldset>
    <p v-else class="scoring-evidence__note">关键步骤：{{ skills[0]?.name ?? '暂未关联，可稍后在题库补齐' }}</p>
    <div class="scoring-evidence__fields">
      <label>
        <span>判定依据</span>
        <textarea v-model="model.justification" class="app-input" rows="2" :disabled="disabled" />
      </label>
      <label>
        <span>参考结果</span>
        <textarea v-model="model.answer_anchor" class="app-input" rows="2" :disabled="disabled" />
      </label>
      <label class="scoring-evidence__wide">
        <span>怎样算达成</span>
        <textarea v-model="model.observable_evidence" class="app-input" rows="3" :disabled="disabled"
          placeholder="写清必须同时满足的数学要求" />
      </label>
      <label>
        <span>答案判定方式<span v-if="!model.answer_kind"> · 原步骤存在冲突，请选择</span></span>
        <AppSelect v-select-input v-model="model.answer_kind" :disabled="disabled" placeholder="请选择判定方式"
          aria-label="答案判定方式" @change="emit('change')">
          <TOption value="fixed" label="固定答案，接受数学等价写法" />
          <TOption value="conditions" label="满足全部条件即可，参考结果只作示例" />
        </AppSelect>
      </label>
      <div>
        <span class="scoring-evidence__label">保留的知识关联</span>
        <p class="scoring-evidence__note">{{ model.linkChoices.filter(item => !item.key.startsWith('sk_')).map(item => item.name).join('、') || '暂未关联，可稍后在题库补齐' }}</p>
      </div>
      <label>
        <span>也算达成，每行一条</span>
        <textarea class="app-input" :value="lines.equivalent_rules" rows="2" :disabled="disabled"
          @input="updateLines('equivalent_rules', $event)" />
      </label>
      <label>
        <span>不算达成，每行一条</span>
        <textarea class="app-input" :value="lines.counterexamples" rows="2" :disabled="disabled"
          @input="updateLines('counterexamples', $event)" />
      </label>
      <fieldset v-if="dependencies.length" class="scoring-evidence__dependencies scoring-evidence__wide">
        <legend>本步骤依赖哪些更早的步骤</legend>
        <TCheckbox v-for="dependency in dependencies" :key="dependency.id" class="scoring-evidence__option"
          :checked="model.depends_on.includes(dependency.id)" :disabled="disabled"
          @change="value => toggleDependency(dependency.id, value)">{{ dependency.label }}</TCheckbox>
      </fieldset>
    </div>
  </div>
</template>
