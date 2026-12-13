<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import FeedbackBanner from '@/components/design-system/FeedbackBanner.vue'
import AppButton from '@/components/design-system/AppButton.vue'
import { FileText, Table2, ScanLine, Users, ExternalLink } from '@lucide/vue'

import { computed, nextTick, ref, watch } from 'vue'
import { studentsRouteDefinition } from '../../navigation'

import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { SessionDraftOutcomeUnknownError, useSessionStore } from '../../stores/session'
import { ApiError } from '../../api/errors'
import type { SessionKind } from '../../api/sessions'

defineProps<{ importLayout?: boolean }>()
const emit = defineEmits<{ continue: [] }>()
const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()
const name = ref('')
const curriculumVolumeId = ref<string | null>(null)
const kind = defineModel<SessionKind>('kind', { default: 'scan' })
const examDate = ref('')
const busy = ref(false)
const message = ref('')
const messageTone = ref<'success' | 'error' | 'warning'>('error')
const volumeManuallyChanged = ref(false)

function resetFields(): void {
  const value = sessionStore.currentSession
  volumeManuallyChanged.value = false
  name.value = value?.name ?? ''
  curriculumVolumeId.value = value?.curriculum_volume_id ?? curriculumScope.selectedVolumeId
  examDate.value = value?.exam_date ?? ''
  if (value) kind.value = 'scan'
  message.value = ''
}

watch([
  () => sessionStore.currentSession?.id,
  () => sessionStore.currentSession?.name,
  () => sessionStore.currentSession?.curriculum_volume_id,
], resetFields, { immediate: true })

watch([name, curriculumVolumeId, kind, examDate], () => {
  if (!busy.value && messageTone.value !== 'warning') message.value = ''
}, { flush: 'sync' })

watch(kind, async () => {
  if (sessionStore.currentSession) return
  await nextTick()
  document.getElementById(name.value.trim() && kind.value === 'zhixue_import'
    ? 'session-draft-exam-date' : 'session-draft-name')?.focus()
})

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

function cancelChanges(): void {
  resetFields()
  curriculumVolumeId.value = sessionStore.currentSession?.curriculum_volume_id ?? null
  volumeManuallyChanged.value = true
  document.getElementById('session-draft-name')?.focus()
}

function writeErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.code === 'session_name_conflict') {
    return '已存在同名考试，请换一个名称。'
  }
  return fallback
}

async function createDraft(): Promise<void> {
  if (busy.value || !name.value.trim() || (kind.value === 'zhixue_import' && !examDate.value)) return
  busy.value = true
  message.value = ''
  try {
    const created = await sessionStore.createDraft(name.value, {
      curriculumVolumeId: curriculumVolumeId.value,
      kind: kind.value,
      examDate: kind.value === 'zhixue_import' ? examDate.value : null,
    })
    if (sessionStore.currentSession?.id !== created.id) return
    messageTone.value = 'success'
    message.value = '考试草稿已创建。'
    emit('continue')
  } catch (error) {
    messageTone.value = error instanceof SessionDraftOutcomeUnknownError ? 'warning' : 'error'
    message.value = error instanceof SessionDraftOutcomeUnknownError
      ? '创建结果未知，暂时无法核对考试列表。为避免重复创建，请恢复连接后刷新页面确认。'
      : writeErrorMessage(error, '服务器未创建考试草稿，请检查名称后重试。')
  } finally {
    busy.value = false
  }
}

async function renameDraft(): Promise<void> {
  if (busy.value || !name.value.trim() || !isDirty.value) return
  const id = sessionStore.currentSession?.id
  busy.value = true
  message.value = ''
  try {
    const renamed = await sessionStore.saveSelectedMetadata(
      name.value,
      curriculumVolumeId.value,
    )
    if (sessionStore.currentSession?.id !== id) return
    name.value = renamed.name
    curriculumVolumeId.value = renamed.curriculum_volume_id ?? null
    messageTone.value = 'success'
    message.value = '考试信息已保存。'
  } catch (error) {
    if (sessionStore.currentSession?.id !== id) return
    messageTone.value = 'error'
    message.value = writeErrorMessage(error, '考试信息保存结果未能确认，请核对后重试。')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section
    id="session-draft-title"
    class="session-draft-panel"
    :class="{ 'import-draft': importLayout, 'session-draft-panel--new': !importLayout && !sessionStore.currentSession }"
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
          <template v-if="isDirty">
            <AppButton type="submit" variant="secondary" class="import-draft__save"
              :loading="busy" :disabled="!name.trim()">保存考试信息</AppButton>
            <AppButton variant="ghost" :disabled="busy" @click="cancelChanges">撤销修改</AppButton>
          </template>
        </div>
        <FeedbackBanner v-if="message" :tone="messageTone" :description="message" />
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
      <FeedbackBanner v-if="message" :tone="messageTone" :description="message" />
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
      <h2 v-if="!sessionStore.currentSession" class="session-draft-panel__heading">新建考试</h2>
      <div class="session-draft-panel__field">
        <label for="session-draft-name">考试名称</label>
        <input class="app-input"
          id="session-draft-name"
          v-model="name"
          placeholder="例如：第七周数学月考"
          :aria-invalid="messageTone === 'error' && !!message"
          :aria-describedby="message ? 'session-draft-feedback' : undefined"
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
      </template>
      <AppButton variant="primary"
        v-if="isDirty"
        type="submit"
        :loading="busy"
        :loading-label="sessionStore.currentSession ? '正在保存考试信息' : '正在创建草稿'"
        :disabled="busy || !name.trim() || (kind === 'zhixue_import' && !examDate)"
      >
        {{ sessionStore.currentSession ? '保存考试信息' : '创建草稿' }}
      </AppButton>
      <AppButton v-if="sessionStore.currentSession && isDirty" variant="ghost" :disabled="busy" @click="cancelChanges">撤销修改</AppButton>
      <p v-if="!sessionStore.currentSession && !curriculumVolumeId" class="session-draft-panel__hint">
        可以先创建草稿，分析试卷前需选好所属教学学期。
      </p>
      <FeedbackBanner v-if="message" id="session-draft-feedback" :tone="messageTone" :description="message" />
    </form>
    <div v-if="!importLayout && !sessionStore.currentSession" class="session-draft-panel__materials">
      <h3>扫描批改需要的材料</h3>
      <div>
        <FileText :size="18" aria-hidden="true" />
        <div><strong>试卷与参考答案</strong><p>创建草稿后上传。可合成 1 个文件或分为 2 个文件，支持 DOCX 和 PDF。</p></div>
      </div>
      <div>
        <ScanLine :size="18" aria-hidden="true" />
        <div><strong>双页样卷</strong><p>保存评分依据后，用 PDF 样卷核对正反面和每道题的作答区域。</p></div>
      </div>
      <div>
        <Users :size="18" aria-hidden="true" />
        <div><strong>学生名单</strong><p>预检时用于匹配答卷。可提前核对姓名、学号和班级。</p>
          <RouterLink :to="studentsRouteDefinition.path" target="_blank" rel="noopener" class="app-text-action">
            核对学生名单<ExternalLink :size="14" aria-hidden="true" /><span class="sr-only">（新窗口）</span>
          </RouterLink>
        </div>
      </div>
    </div>
  </section>
</template>
