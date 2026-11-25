<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Checkbox as TCheckbox, Option as TOption, OptionGroup as TOptionGroup } from 'tdesign-vue-next'
import { questionBankApi, type EssayCatalog, type EssayPart, type EssayTask } from '../../api/question-bank'
import { vSelectInput } from '../../lib/utils'
import AppSelect from '../design-system/AppSelect.vue'
import AppButton from '../design-system/AppButton.vue'

const parts = defineModel<EssayPart[]>({ required: true })
const catalog = ref<EssayCatalog>()
const error = ref('')
async function load() {
  try { catalog.value = await questionBankApi.essayCatalog(); error.value = '' }
  catch { error.value = '解答任务词表读取失败' }
}
onMounted(load)
function add(part: EssayPart) {
  part.tasks.push({ kind: '', tool: '', object: '', grid: false, application: false, purpose: '', basis: '' })
  if (part.pending_reason === '小问未归类') part.pending_reason = ''
}
function changeKind(task: EssayTask, value: string) {
  task.kind = value
  if (value !== '几何作图') { task.tool = ''; task.grid = false }
  else if (!task.tool) task.tool = '待核对'
}
</script>

<template>
  <fieldset class="qb-essay-editor">
    <legend>逐问解答任务</legend>
    <p v-if="error" role="alert">{{ error }} <AppButton size="small" variant="ghost" @click="load">重试</AppButton></p>
    <p v-if="!parts.length" class="qb-help">当前没有可对应的小问，请先核对本题解题资料。</p>
    <fieldset v-for="part in parts" :key="part.part_id">
      <legend>{{ part.label }}</legend>
      <div v-for="(task, i) in part.tasks" :key="i" class="qb-essay-task">
        <label>任务<AppSelect v-select-input class="app-select" :value="task.kind" @change="value => changeKind(task, String(value))">
          <TOption value="" label="选择任务" /><TOptionGroup v-for="(kinds, group) in catalog?.groups" :key="group" :label="group"><TOption v-for="kind in kinds" :key="kind" :value="kind" :label="kind" /></TOptionGroup>
        </AppSelect></label>
        <label>对象<AppSelect v-select-input class="app-select" v-model="task.object"><TOption value="" label="无" /><TOption v-for="object in catalog?.objects" :key="object" :label="object" :value="object" /></AppSelect></label>
        <label v-if="task.kind === '几何作图'">工具<AppSelect v-select-input class="app-select" v-model="task.tool"><TOption v-for="tool in catalog?.tools" :key="tool" :label="tool" :value="tool" /></AppSelect></label>
        <TCheckbox v-if="task.kind === '几何作图'" v-model="task.grid">格点条件</TCheckbox>
        <TCheckbox v-model="task.application">解决实际问题</TCheckbox>
        <label v-if="task.application">实际目的<input class="app-input" v-model="task.purpose" placeholder="同一目的用同一短语"></label>
        <label class="qb-essay-basis">题面依据<input class="app-input" v-model="task.basis" placeholder="概括学生必须交出的结果"></label>
        <AppButton size="small" variant="ghost" @click="part.tasks.splice(i, 1)">移除任务</AppButton>
      </div>
      <AppButton size="small" variant="ghost" :disabled="!catalog" @click="add(part)">添加任务</AppButton>
      <label>待核对原因<input class="app-input" v-model="part.pending_reason" placeholder="该问已判完整时留空"></label>
    </fieldset>
  </fieldset>
</template>

<style scoped>
.qb-essay-editor, .qb-essay-editor fieldset { display: grid; gap: 8px; min-width: 0; border: 1px solid var(--color-border-subtle); }
.qb-essay-task { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.qb-essay-editor label { display: grid; gap: 4px; }
.qb-essay-basis { flex: 1 1 100%; }
</style>
