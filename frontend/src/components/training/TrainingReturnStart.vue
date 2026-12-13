<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref, watch } from 'vue'
import type { PersonalizedPaperInstance } from '../../api/training'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import { X } from '@lucide/vue'
const props = defineProps<{ instances: PersonalizedPaperInstance[]; busy: boolean; supplement?: boolean }>()
const emit = defineEmits<{ import: [files: File[], ids?: string[]] }>()
const selectedIds = ref<string[]>([])
const files = ref<File[]>([])
const adjusting = ref(false)
const frozen = computed(() => props.instances.filter(p => p.status === 'frozen'))
watch(frozen, value => {
  const latest = new Map<string, PersonalizedPaperInstance>()
  for (const p of value) if (!latest.has(p.student_id) || latest.get(p.student_id)!.series_version < p.series_version) latest.set(p.student_id, p)
  selectedIds.value = [...latest.values()].map(p => p.paper_instance_id)
}, { immediate: true })
const removed = ref<{ file: File; index: number }>()
function setFiles(list?: FileList | null) {
  if (!list?.length || props.busy) return
  files.value = [...list]
  removed.value = undefined
}
function choose(event: Event) {
  const input = event.target as HTMLInputElement
  setFiles(input.files)
  input.value = ''
}
function removeFile(index: number) {
  const file = files.value.splice(index, 1)[0]
  if (file) removed.value = { file, index }
}
function undoRemove() {
  if (removed.value) files.value.splice(removed.value.index, 0, removed.value.file)
  removed.value = undefined
}
function drop(event: DragEvent) { setFiles(event.dataTransfer?.files) }
function submit() { emit('import', [...files.value], props.supplement ? undefined : [...selectedIds.value]) }
</script>
<template>
  <section class="return-start" aria-label="回收答卷">
    <h2 v-if="!supplement">回收答卷</h2>
    <p v-if="!frozen.length && !supplement">先生成 PDF 训练卷，再回收答卷。</p>
    <template v-else>
      <div v-if="!supplement" class="return-start__count">本次回收 <b>{{ selectedIds.length }}</b> 份训练卷（默认每人最近生成的试卷）<AppButton variant="disclosure" :aria-expanded="adjusting" @click="adjusting = !adjusting">{{ adjusting ? '收起' : '调整' }}</AppButton></div>
      <Transition name="fx-disclosure">
        <fieldset v-if="adjusting && !supplement"><legend class="sr-only">选择回收训练卷</legend><TCheckbox v-for="p in frozen" :key="p.paper_instance_id" :checked="selectedIds.includes(p.paper_instance_id)" @change="checked => selectedIds = checked ? [...selectedIds, p.paper_instance_id] : selectedIds.filter(value => value !== p.paper_instance_id)" :value="p.paper_instance_id" :disabled="busy">{{ p.student_name || p.student_code || p.student_id }} · {{ p.created_at?.slice(0, 16) || '已保存' }} · {{ p.pages.length }} 页</TCheckbox></fieldset>
      </Transition>
      <label class="return-dropzone" @dragover.prevent @drop.prevent="drop"><strong>选择或拖入扫描文件</strong><span>PDF / JPG / PNG，可多选</span><input type="file" multiple accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" :disabled="busy" @change="choose"></label>
      <div v-if="files.length || removed" class="return-files">
        <div role="status">
          已选 {{ files.length }} 个文件
          <AppButton v-if="removed" variant="ghost" size="small" :disabled="busy" @click="undoRemove">撤销移除</AppButton>
        </div>
        <ul v-if="files.length">
          <li v-for="(file, i) in files" :key="i">
            <span>{{ file.name }}</span>
            <AppIconButton :label="`移除 ${file.name}`" :icon="X" size="small" :disabled="busy" @click="removeFile(i)" />
          </li>
        </ul>
      </div>
      <p v-if="!supplement && !selectedIds.length" role="status">请在「调整」中选择至少一份训练卷。</p>
      <AppButton variant="primary" :disabled="!files.length || (!supplement && !selectedIds.length)"
        :loading="busy" loading-label="正在识别归组" @click="submit">导入并归组（{{ files.length }} 个文件）</AppButton>
    </template>
  </section>
</template>
<style scoped>
.return-start{max-width:760px;padding:var(--space-5);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);background:var(--color-bg-surface);font-size:var(--font-size-dense)}
.return-start h2{font-size:var(--font-size-h3);margin:0 0 var(--space-3)}.return-start__count{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2);margin-bottom:var(--space-3)}
fieldset{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:var(--space-2);margin:0 0 var(--space-3);padding:var(--space-3);border:1px solid var(--color-border-subtle);border-radius:var(--radius-control)}fieldset label{display:flex;align-items:center;gap:var(--space-2)}
.return-dropzone{position:relative;display:flex;flex-direction:column;align-items:center;gap:var(--space-2);padding:var(--space-6);border:1px dashed var(--color-border-strong);border-radius:var(--radius-panel);cursor:pointer;margin-bottom:var(--space-3)}.return-dropzone:focus-within{box-shadow:var(--focus-ring)}.return-dropzone input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}.return-dropzone span{font-size:var(--font-size-caption);color:var(--color-text-muted)}
.return-files{margin-block:var(--space-3);overflow-wrap:anywhere}.return-files ul{max-block-size:23vh;overflow:auto;padding:0;margin:var(--space-2) 0;color:var(--color-text-secondary)}
.return-files li{display:flex;align-items:center;justify-content:space-between;gap:var(--space-2)}
fieldset{max-block-size:28vh;overflow:auto;min-width:0;overflow-wrap:anywhere}
</style>
