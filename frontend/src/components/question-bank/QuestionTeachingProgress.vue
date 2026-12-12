<script setup lang="ts">
import { computed, ref } from 'vue'
import { Option as TOption } from 'tdesign-vue-next'
import { ApiError } from '../../api/errors'
import { vSelectInput } from '../../lib/utils'
import {
  questionBankApi, teachingProgressSourceLabels,
  type QuestionBankDetail, type QuestionTeachingProgressChange,
} from '../../api/question-bank'
import { curriculumVolumeAbbrev } from '../../lib/curriculum-label'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppButton from '../design-system/AppButton.vue'
import AppSelect from '../design-system/AppSelect.vue'

const props = defineProps<{ question: QuestionBankDetail }>()
const bank = useQuestionBankStore()
const scope = useCurriculumScopeStore()
const progress = computed(() => props.question.teaching_progress)
const volumeId = ref(progress.value?.source && !progress.value.released ? progress.value.effective_min_volume_id : '')
const saving = ref<QuestionTeachingProgressChange['mode'] | null>(null)
const error = ref('')
const conflict = ref(false)
const saved = ref(false)
const summary = computed(() => {
  const value = progress.value
  if (value?.released) return '已确认本册可用'
  if (!value?.source) return '自动检测'
  const volume = curriculumVolumeAbbrev(value.effective_min_volume_label)
  return value.source === 'teacher' ? `最低适用 ${volume}` : `含超纲解法（建议≥${volume}）`
})

function loadVolumes(event: Event) {
  if (event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open) {
    void scope.initialize()
  }
}

async function save(change: QuestionTeachingProgressChange) {
  const { id, revision } = props.question
  saving.value = change.mode
  error.value = ''
  conflict.value = false
  saved.value = false
  try {
    const updated = await questionBankApi.setTeachingProgress(id, revision, change)
    if (bank.selectedQuestionId === id) bank.detail = updated
    const row = bank.questions.find(question => question.id === id)
    if (row) {
      row.revision = updated.revision
      row.teaching_progress = updated.teaching_progress
    }
    const next = updated.teaching_progress
    volumeId.value = next?.source && !next.released ? next.effective_min_volume_id : ''
    saved.value = true
  } catch (cause) {
    conflict.value = cause instanceof ApiError && cause.code === 'question_write_conflict'
    error.value = conflict.value ? '题目已更新，请重新载入详情后再保存。' : '教学进度暂未保存，请稍后重试。'
  } finally {
    saving.value = null
  }
}
</script>

<template>
  <details class="qb-essay-facts qb-teaching-progress" @toggle="loadVolumes">
    <summary>教学进度 · {{ summary }}</summary>
    <div class="qb-teaching-progress__fields">
      <p v-if="progress?.source">{{ teachingProgressSourceLabels[progress.source] }}</p>
      <ul v-if="progress?.evidence.length">
        <li v-for="reason in progress.evidence" :key="reason">{{ reason }}</li>
      </ul>
      <label>
        最低适用册别
        <AppSelect v-select-input v-model="volumeId" class="app-select" aria-label="最低适用册别"
          :disabled="saving !== null || scope.loadState !== 'ready'">
          <TOption value="" label="请选择册别" />
          <TOption v-for="volume in scope.volumes" :key="volume.id" :value="volume.id" :label="volume.label" />
        </AppSelect>
      </label>
      <p v-if="scope.loadState === 'error'" role="alert">
        册别目录暂时无法读取。
        <AppButton variant="ghost" size="small" @click="scope.initialize()">重试</AppButton>
      </p>
      <div class="qb-teaching-progress__actions">
        <AppButton type="button" variant="secondary" size="small"
          :disabled="saving !== null || !volumeId || scope.loadState !== 'ready'"
          :loading="saving === 'set'" loading-label="正在保存册别"
          @click="save({ mode: 'set', min_volume_id: volumeId })">保存册别</AppButton>
        <AppButton v-if="!progress?.released" type="button" variant="ghost" size="small"
          :disabled="saving !== null" :loading="saving === 'release'"
          loading-label="正在放行" @click="save({ mode: 'release' })">已确认本册可用</AppButton>
        <AppButton v-if="progress?.source === 'teacher'" type="button" variant="ghost" size="small"
          :disabled="saving !== null" :loading="saving === 'auto'"
          loading-label="正在恢复" @click="save({ mode: 'auto' })">恢复自动检测</AppButton>
      </div>
      <p v-if="saved" role="status">教学进度已保存</p>
      <p v-if="error" role="alert">
        {{ error }}
        <AppButton v-if="conflict" variant="ghost" size="small"
          @click="bank.selectQuestion(question.id)">重新载入</AppButton>
      </p>
    </div>
  </details>
</template>

<style scoped>
.qb-teaching-progress__fields,
.qb-teaching-progress__fields label { display: grid; gap: 6px; }
.qb-teaching-progress__fields { margin-block: 6px; }
.qb-teaching-progress__fields p,
.qb-teaching-progress__fields ul { margin: 0; overflow-wrap: anywhere; }
.qb-teaching-progress__fields ul { padding-inline-start: 1.25em; list-style: disc; }
.qb-teaching-progress__actions { display: flex; flex-wrap: wrap; gap: 6px; }
</style>
