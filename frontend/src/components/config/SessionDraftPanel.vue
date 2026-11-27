<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import AppButton from '@/components/design-system/AppButton.vue'
import { FileText, Table2, ScanLine } from '@lucide/vue'

import { computed, ref, watch } from 'vue'

import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { SessionDraftOutcomeUnknownError, useSessionStore } from '../../stores/session'
import { ApiError } from '../../api/errors'
import type { SessionKind } from '../../api/sessions'

const props = defineProps<{ importLayout?: boolean }>()
const emit = defineEmits<{ continue: [] }>()
const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()
const name = ref('')
const curriculumVolumeId = ref<string | null>(null)
const kind = defineModel<SessionKind>('kind', { default: 'scan' })
const examDate = ref('')
const busy = ref(false)
const message = ref('')
const volumeManuallyChanged = ref(false)

watch(
  () => sessionStore.currentSession,
  (value) => {
    volumeManuallyChanged.value = false
    name.value = value?.name ?? ''
    curriculumVolumeId.value = value?.curriculum_volume_id
      ?? curriculumScope.selectedVolumeId
    examDate.value = value?.exam_date ?? ''
    if (value) kind.value = 'scan'
  },
  { immediate: true },
)

// 未在本面板手动改过、且当前考试没有自己保存的学期时，跟随顶部全局教学学期。
watch(
  () => curriculumScope.selectedVolumeId,
  (volumeId) => {
    if (volumeManuallyChanged.value) return
    if (sessionStore.currentSession?.curriculum_volume_id) return
    curriculumVolumeId.value = volumeId
  },
)

const curriculumOptions = computed(() => curriculumScope.volumes)

const isDirty = computed(() => {
  const current = sessionStore.currentSession
  if (!current) return true
  return name.value !== current.name
    || curriculumVolumeId.value !== current.curriculum_volume_id
})

function writeErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.code === 'session_name_conflict') {
    return '已存在同名考试，请换一个名称。'
  }
  return fallback
}

async function createDraft(): Promise<void> {
  busy.value = true
  message.value = ''
  try {
    await sessionStore.createDraft(name.value, {
      curriculumVolumeId: curriculumVolumeId.value,
      kind: kind.value,
      examDate: kind.value === 'zhixue_import' ? examDate.value : null,
    })
    message.value = '考试草稿已创建。'
    if (props.importLayout) emit('continue')
  } catch (error) {
    message.value = error instanceof SessionDraftOutcomeUnknownError
      ? '创建结果未知，暂时无法核对考试列表。为避免重复创建，请恢复连接后刷新页面确认。'
      : writeErrorMessage(error, '服务器未创建考试草稿，请检查名称后重试。')
  } finally {
    busy.value = false
  }
}

async function renameDraft(): Promise<void> {
  busy.value = true
  message.value = ''
  try {
    const renamed = await sessionStore.saveSelectedMetadata(
      name.value,
      curriculumVolumeId.value,
    )
    name.value = renamed.name
    message.value = `考试信息已保存为“${renamed.name}”。`
  } catch (error) {
    message.value = writeErrorMessage(error, '考试名称未更新，请重试。')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section
    id="session-draft-title"
    class="session-draft-panel"
    :class="{ 'import-draft': importLayout }"
    tabindex="-1"
    aria-label="考试草稿"
  >
    <form v-if="importLayout" class="import-draft__form"
      :class="{ 'import-draft__form--compact': sessionStore.currentSession }"
      @submit.prevent="sessionStore.currentSession ? renameDraft() : createDraft()">
      <template v-if="sessionStore.currentSession">
        <div class="import-draft__row">
          <label class="import-draft__field"><span>考试名称</span>
            <input id="session-draft-name" v-model="name" class="app-input" :disabled="busy"
              required maxlength="200" placeholder="例如：第七周月考" autocomplete="off">
          </label>
          <label class="import-draft__field import-draft__field--volume"><span>所属教学学期</span>
            <TSelect v-select-input id="session-draft-curriculum" :value="curriculumVolumeId ?? ''" class="app-select"
              :disabled="busy || curriculumScope.loadState === 'loading'" @change="curriculumVolumeId = typeof $event === 'string' && $event ? $event : null; volumeManuallyChanged = true">
              <TOption value="" label="暂不归类" />
              <TOption v-for="volume in curriculumOptions" :key="volume.id" :value="volume.id" :label="(volume.label)" />
            </TSelect>
          </label>
          <div class="import-draft__field import-draft__field--date"><span>考试日期</span><strong>{{ sessionStore.currentSession.exam_date || '未记录日期' }}</strong></div>
          <AppButton v-if="isDirty" type="submit" variant="secondary" class="import-draft__save"
            :loading="busy" :disabled="!name.trim()">保存考试信息</AppButton>
        </div>
        <FeedbackBanner v-if="message" role="status" tone="info" :description="message" />
      </template>
      <template v-else>
      <header class="import-section-heading">
        <div><h2>考试信息</h2></div>
        <label class="import-draft__kind">
          <span class="sr-only">考试方式</span>
          <TSelect v-select-input v-model="kind" class="app-select" :disabled="busy">
            <TOption value="scan" label="扫描批改" title="扫描批改（周测等）" />
            <TOption value="zhixue_import" label="导入成绩" title="导入已有考试成绩" />
          </TSelect>
        </label>
      </header>
      <div class="import-draft__fields">
        <label>考试名称
          <input id="session-draft-name" v-model="name" class="app-input" :disabled="busy"
            required maxlength="200" placeholder="例如：第七周月考" autocomplete="off">
        </label>
        <label>所属教学学期
          <TSelect v-select-input id="session-draft-curriculum" :value="curriculumVolumeId ?? ''" class="app-select"
            :disabled="busy || curriculumScope.loadState === 'loading'" @change="curriculumVolumeId = typeof $event === 'string' && $event ? $event : null; volumeManuallyChanged = true">
            <TOption value="" label="暂不归类" />
            <TOption v-for="volume in curriculumOptions" :key="volume.id" :value="volume.id" :label="(volume.label)" />
          </TSelect>
        </label>
        <label>考试日期
          <input id="session-draft-exam-date" v-model="examDate" type="date" class="app-input"
            required :disabled="busy">
        </label>
      </div>
      <div class="import-materials">
        <h3>这次需要准备的材料</h3>
        <div class="import-facts">
          <div><FileText aria-hidden="true" /><div><strong>试卷与参考答案</strong><p>Word（.docx）或 PDF，可合并或分开。</p></div></div>
          <div><Table2 aria-hidden="true" /><div><strong>学生成绩表</strong><p>Excel 或 CSV，核对原卷分值后导入。</p></div></div>
          <div><ScanLine aria-hidden="true" /><div><strong>答题卡 · 可选</strong><p>可同时上传或稍后补传，用于作答诊断。</p></div></div>
        </div>
      </div>
      <FeedbackBanner v-if="message" role="status" tone="info" :description="message" />
      <footer class="import-actions-bar">
        <div class="import-actions-bar__actions">
          <AppButton type="submit" variant="primary"
            :loading="busy" :disabled="!name.trim() || !examDate">创建草稿并继续</AppButton>
        </div>
      </footer>
      </template>
    </form>
    <form v-else
      class="session-draft-panel__form"
      @submit.prevent="sessionStore.currentSession ? renameDraft() : createDraft()"
    >
      <div class="session-draft-panel__field">
        <label for="session-draft-name">考试名称</label>
        <input class="app-input"
          id="session-draft-name"
          v-model="name"
          :disabled="busy"
          required
          maxlength="200"
          autocomplete="off"
        >
      </div>
      <div class="session-draft-panel__field">
        <label for="session-draft-curriculum">所属教学学期</label>
        <TSelect v-select-input class="app-select"
          id="session-draft-curriculum"
          :value="curriculumVolumeId ?? ''"
          :disabled="busy || curriculumScope.loadState === 'loading'"
          @change="curriculumVolumeId = typeof $event === 'string' && $event ? $event : null; volumeManuallyChanged = true"
        >
          <TOption value="" label="暂不归类" />
          <TOption v-for="volume in curriculumOptions" :key="volume.id" :value="volume.id" :label="volume.label" />
        </TSelect>
      </div>
      <template v-if="!sessionStore.currentSession">
        <div class="session-draft-panel__field">
          <label for="session-draft-kind">考试方式</label>
          <TSelect v-select-input class="app-select"
            id="session-draft-kind"
            v-model="kind"
            :disabled="busy"
          >
            <TOption value="scan" label="扫描批改" title="扫描批改（周测等）" />
            <TOption value="zhixue_import" label="导入成绩" title="导入已有考试成绩" />
          </TSelect>
        </div>
        <p v-if="kind === 'zhixue_import'" class="session-draft-panel__hint">
          上传本次试卷、参考答案和成绩表。答题卡可同时上传或稍后补传，用于作答诊断。
        </p>
        <template v-if="kind === 'zhixue_import'">
          <label class="sr-only" for="session-draft-exam-date">考试日期</label>
          <input class="app-input"
            id="session-draft-exam-date"
            v-model="examDate"
            type="date"
            required
            :disabled="busy"
          >
        </template>
      </template>
      <AppButton variant="primary"
        v-if="isDirty"
        type="submit"
        :disabled="busy || !name.trim() || (kind === 'zhixue_import' && !examDate)"
      >
        {{ sessionStore.currentSession ? '保存考试信息' : '创建草稿' }}
      </AppButton>
      <FeedbackBanner v-if="message" role="status" tone="info" :description="message" />
    </form>
  </section>
</template>
