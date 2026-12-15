<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, onMounted, ref } from 'vue'
import { Check, Pencil, Plus, Search, Trash2 } from '@lucide/vue'

import { ApiError } from '../../api/errors'
import { curriculumVolumeAbbrev } from '../../lib/curriculum-label'
import { formatSessionDate } from '../../lib/session-date'
import { examStatusLabel, examStatusTone } from '../../lib/session-status'
import { useSessionDeletion } from '../../composables/useSessionDeletion'
import { useSessionSwitch } from '../../composables/useSessionSwitch'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useSessionStore } from '../../stores/session'
import type { SessionSummary } from '../../api/sessions'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'

const emit = defineEmits<{ navigate: [] }>()

const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()
const { switchSession, startNewSession } = useSessionSwitch()
const deletion = useSessionDeletion()

const query = ref('')
const search = ref<HTMLInputElement | null>(null)
const list = ref<HTMLElement | null>(null)
const refreshing = ref(false)
const refreshError = ref(false)
const renaming = ref(false)
const deletionBusy = computed(() => ['working', 'loading'].includes(deletion.state.value))
const busy = computed(() => renaming.value || deletionBusy.value)
/* 学期筛选是抽屉内的本地筛选，不改动全局教学学期 */
const volumeFilter = ref('')
const renamingId = ref<number | null>(null)
const renameValue = ref('')
const renameError = ref('')
let renameInputEl: HTMLInputElement | null = null

const volumeLabelById = computed(() => {
  const map = new Map<string, string>()
  for (const volume of curriculumScope.volumes) map.set(volume.id, volume.label)
  return map
})

const sortedSessions = computed(() => [...sessionStore.sessions].sort((left, right) => {
  const leftTime = left.created_at ? new Date(left.created_at).getTime() : 0
  const rightTime = right.created_at ? new Date(right.created_at).getTime() : 0
  return rightTime - leftTime
}))

const filteredSessions = computed(() => {
  const keyword = query.value.trim().toLowerCase()
  return sortedSessions.value.filter((session) => {
    if (volumeFilter.value && session.curriculum_volume_id !== volumeFilter.value) return false
    return !keyword || session.name.toLowerCase().includes(keyword)
  })
})

function focusSearch(): void {
  search.value?.focus()
}

function clearFilters(): void {
  query.value = ''
  volumeFilter.value = ''
  focusSearch()
}

function cancelDeletion(): void {
  const id = deletion.expandedId.value
  if (deletionBusy.value || id === null) return
  deletion.collapse()
  void nextTick(() => {
    const trigger = list.value?.querySelector<HTMLElement>(`[data-delete="${id}"]`)
    if (trigger) trigger.focus({ preventScroll: true })
    else focusSearch()
  })
}

function handleEscape(event: KeyboardEvent): void {
  if (event.isComposing || event.defaultPrevented) return
  if (renamingId.value !== null) {
    event.preventDefault()
    if (!renaming.value) cancelRename()
  } else if (event.target === search.value && query.value) {
    event.preventDefault()
    query.value = ''
  } else if (deletion.expandedId.value !== null) {
    event.preventDefault()
    cancelDeletion()
  }
}

defineExpose({ focusSearch, handleEscape })

const impactLine = computed(() => {
  const reviewed = deletion.impact.value
  if (!reviewed) return ''
  return [
    `${reviewed.permanent_counts.answer_sheets ?? 0} 份答卷`,
    `${reviewed.permanent_counts.grading_results ?? 0} 份批改结果`,
    `${reviewed.storage_counts.owned_files ?? 0} 个文件`,
    `${deletion.deletionRecordTotal.value} 条记录`,
  ].join(' · ')
})

function volumeAbbrev(session: SessionSummary): string {
  const label = session.curriculum_volume_id
    ? volumeLabelById.value.get(session.curriculum_volume_id)
    : null
  return curriculumVolumeAbbrev(label)
}

function volumeFullLabel(session: SessionSummary): string {
  return session.curriculum_volume_id
    ? volumeLabelById.value.get(session.curriculum_volume_id) ?? '未归类'
    : '未归类'
}

function setCurrent(session: SessionSummary): void {
  // 守卫拒绝（待核对提交 / 未保存修改）时保持现状，由 switchSession 自己提示
  void switchSession(session.id)
}

async function goNewSession(): Promise<void> {
  if (await startNewSession()) emit('navigate')
}

/* 函数 ref：v-for 内的 ref 属性会被收集成数组，改用回调拿到单个输入框 */
function setRenameInput(el: unknown): void {
  renameInputEl = el instanceof HTMLInputElement ? el : null
}

function startRename(session: SessionSummary): void {
  deletion.collapse()
  renamingId.value = session.id
  renameValue.value = session.name
  renameError.value = ''
  void nextTick(() => {
    renameInputEl?.focus()
    renameInputEl?.select()
  })
}

function cancelRename(): void {
  const id = renamingId.value
  renamingId.value = null
  renameError.value = ''
  void nextTick(() => {
    const trigger = list.value?.querySelector<HTMLElement>(`[data-rename="${id}"]`)
    if (trigger) trigger.focus({ preventScroll: true })
    else focusSearch()
  })
}

async function saveRename(session: SessionSummary): Promise<void> {
  if (renaming.value || renamingId.value !== session.id) return
  const normalized = renameValue.value.trim()
  if (!normalized) {
    renameError.value = '考试名称不能为空'
    return
  }
  if (normalized === session.name) return cancelRename()
  renaming.value = true
  try {
    await sessionStore.renameSessionById(session.id, normalized)
    cancelRename()
  } catch (error) {
    renameError.value = error instanceof ApiError && error.code === 'session_name_conflict'
      ? '已存在同名考试，请换一个名称。' : '重命名结果未能确认，请稍后重试。'
    void nextTick(() => renameInputEl?.focus())
  } finally {
    renaming.value = false
  }
}

async function refreshList(): Promise<void> {
  refreshing.value = true
  refreshError.value = false
  try {
    await sessionStore.refreshList()
  } catch {
    refreshError.value = true
  } finally {
    refreshing.value = false
  }
}

onMounted(() => {
  if (sessionStore.loadState === 'idle') void sessionStore.initialize()
  else if (sessionStore.loadState === 'ready') void refreshList()
  void curriculumScope.initialize()
})
</script>

<template>
  <div class="session-manager">
    <div class="session-manager__toolbar">
      <label class="session-manager__search">
        <Search :size="14" :stroke-width="1.8" aria-hidden="true" />
        <input ref="search" class="app-input"
          v-model="query"
          type="search"
          :disabled="renamingId !== null"
          placeholder="搜索考试"
          aria-label="搜索考试"
        />
      </label>
      <TSelect v-select-input class="app-select" v-model="volumeFilter" aria-label="按学期筛选" :disabled="renamingId !== null">
        <TOption value="" label="全部学期" />
        <TOption v-for="volume in curriculumScope.volumes" :key="volume.id" :value="volume.id" :label="(volume.label)" />
      </TSelect>
      <AppButton variant="primary" :disabled="busy || renamingId !== null" @click="goNewSession">
        <template #leading><Plus :size="15" aria-hidden="true" /></template>新建考试
      </AppButton>
      <FeedbackBanner v-if="refreshError" tone="warning" description="未能更新考试列表，当前显示上次读取的结果。"
        action-label="重新读取" @action="refreshList" />
      <FeedbackBanner v-if="deletion.notice.value" role="status" tone="info" :description="deletion.notice.value" />
    </div>


    <div v-if="deletion.pendingCleanups.value.length" class="session-manager__cleanup">
      <span class="session-manager__cleanup-text">
        {{ deletion.pendingCleanups.value.length }} 场已删除考试的文件待清理
      </span>
      <AppButton
        v-for="pending in deletion.pendingCleanups.value"
        :key="pending.session_id"
        type="button"
        size="small"
        :disabled="deletion.cleanupBusy.value"
        :aria-label="`重试清理考试 #${pending.session_id}`"
        :title="`考试 #${pending.session_id} · ${pending.deleted_files} 个文件待清理`"
        @click="deletion.retryPendingCleanup(pending)"
      >重试清理</AppButton>
    </div>

    <StatePanel
      v-if="sessionStore.loadState === 'loading' || (refreshing && !sessionStore.sessions.length)"
      compact
      kind="loading"
      title="正在读取考试列表"
    />
    <StatePanel
      v-else-if="sessionStore.loadState === 'error'"
      kind="error"
      :title="sessionStore.errorMessage || '考试列表暂时无法读取'"
      retry-label="重新加载"
      @retry="sessionStore.initialize()"
    />
    <StatePanel v-else-if="sessionStore.sessions.length === 0 && !refreshError" kind="empty" title="还没有考试"
      description="从「新建考试」开始，选择扫描批改或导入已有成绩。" />
    <StatePanel v-else-if="!filteredSessions.length && sessionStore.sessions.length" compact kind="empty" title="没有匹配的考试">
      <template #actions><AppButton size="small" @click="clearFilters">清除筛选</AppButton></template>
    </StatePanel>
    <ul v-else ref="list" class="session-manager__list">
      <li
        v-for="session in filteredSessions"
        :key="session.id"
        class="session-manager__row"
        :class="{
          'is-current': session.id === sessionStore.selectedSessionId,
          'is-expanded': deletion.expandedId.value === session.id,
        }"
      >
        <form v-if="renamingId === session.id" class="session-manager__rename" @submit.prevent="saveRename(session)">
            <input
              :ref="setRenameInput"
              v-model="renameValue"
              class="session-manager__rename-input app-input"
              type="text"
              maxlength="200"
              :disabled="renaming"
              aria-label="重命名考试"
              :aria-invalid="!!renameError"
              :aria-describedby="renameError ? 'session-rename-error' : undefined"
              @input="renameError = ''"
            />
            <AppButton size="small" type="submit" variant="primary" :loading="renaming" :disabled="!renameValue.trim()">保存名称</AppButton>
            <AppButton size="small" :disabled="renaming" @click="cancelRename">取消</AppButton>
        </form>
        <div v-else class="session-manager__row-line">
          <div class="session-manager__name-cell">
              <span class="session-manager__name" :title="session.name">{{ session.name }}</span>
              <span
                v-if="session.id === sessionStore.selectedSessionId"
                class="session-manager__tag"
              >当前</span>
          </div>
          <div class="session-manager__meta">
            <span v-if="volumeAbbrev(session)" class="session-manager__term" :title="volumeFullLabel(session)">{{ volumeAbbrev(session) }}</span>
            <span class="session-manager__date">{{ formatSessionDate(session.created_at) }} 创建</span>
            <span v-if="examStatusTone(session)" class="session-manager__state" :data-tone="examStatusTone(session)">{{ examStatusLabel(session) }}</span>
          </div>
          <span class="session-manager__actions">
            <AppIconButton size="small"
              v-if="session.id !== sessionStore.selectedSessionId"
              type="button"
              label="设为当前考试"
              :disabled="busy || renamingId !== null"
              title="设为当前考试"
              @click="setCurrent(session)"
            ><Check :size="15" :stroke-width="2" aria-hidden="true" /></AppIconButton>
            <AppIconButton size="small"
              type="button"
              label="重命名"
              :disabled="busy || refreshing || renamingId !== null"
              :data-rename="session.id"
              title="重命名"
              @click="startRename(session)"
            ><Pencil :size="15" :stroke-width="1.8" aria-hidden="true" /></AppIconButton>
            <AppIconButton size="small"
              type="button"
              class="is-danger"
              :disabled="busy || renamingId !== null"
              :label="`删除 ${session.name}`"
              :data-delete="session.id"
              :title="`删除 ${session.name}`"
              :aria-expanded="deletion.expandedId.value === session.id"
              @click="deletion.toggle(session.id)"
            ><Trash2 :size="15" :stroke-width="1.8" aria-hidden="true" /></AppIconButton>
          </span>
        </div>
        <p v-if="renamingId === session.id && renameError" id="session-rename-error" class="session-manager__row-error" role="alert">
          {{ renameError }}
        </p>
        <Transition name="fx-disclosure">
          <div
            v-if="deletion.expandedId.value === session.id"
            class="session-manager__detail"
          >
            <p
              v-if="deletion.state.value === 'loading'"
              class="session-manager__detail-line"
              role="status"
            >正在核对删除范围…</p>
            <template v-else-if="deletion.impact.value?.session.id === session.id && deletion.state.value !== 'error'">
              <p class="session-manager__detail-line">{{ impactLine }}</p>
              <p class="session-manager__detail-danger">永久删除，无法恢复；学生名单和题库试题保留。</p>
              <div class="session-manager__detail-actions">
                <p
                  v-if="!deletion.impact.value.can_permanently_delete"
                  class="session-manager__detail-blocked"
                >{{ deletion.rowMessage.value }}</p>
                <AppButton v-else variant="danger" size="small"
                  :loading="deletion.state.value === 'working'" loading-label="正在彻底删除"
                  @click="deletion.submitDeletion()">彻底删除</AppButton>
                <AppButton
                  type="button"
                  size="small"
                  :disabled="deletionBusy"
                  @click="cancelDeletion"
                >取消</AppButton>
              </div>
            </template>
            <div v-else class="session-manager__detail-actions">
              <p class="session-manager__detail-error" role="alert">{{ deletion.rowMessage.value }}</p>
              <AppButton
                type="button"
                variant="ghost" size="small" @click="deletion.review(session.id)"
              >重新查看影响</AppButton>
            </div>
          </div>
        </Transition>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.session-manager {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  gap: var(--space-3);
}

.session-manager p {
  margin: 0;
}

.session-manager__toolbar {
  display: flex;
  flex-wrap: wrap;
  min-width: 0;
  align-items: center;
  gap: var(--space-2);
}

.session-manager__search {
  position: relative;
  min-width: 0;
  flex: 1 1 12rem;
  color: var(--color-text-muted);
}

.session-manager__search svg {
  position: absolute;
  inset-inline-start: var(--space-3);
  top: 50%;
  transform: translateY(-50%);
  pointer-events: none;
}

.session-manager .session-manager__search input.app-input {
  width: 100%;
  padding-inline-start: var(--space-7);
}

.session-manager__toolbar .app-select {
  flex: none;
  max-width: 150px;
  --app-control-height: var(--control-height-default);
  --app-control-font-size: var(--font-size-dense);
}

.session-manager__cleanup {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px var(--space-2);
  padding: 6px 10px;
  border: var(--border-width) solid color-mix(in srgb, var(--color-danger) 35%, var(--color-border-default));
  border-radius: var(--radius-control);
  background: var(--color-danger-subtle);
}

.session-manager__cleanup-text {
  color: var(--color-danger);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
}

.session-manager__list {
  display: grid;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  min-width: 0;
  margin: 0;
  padding: 0;
  gap: 2px;
  list-style: none;
}

.session-manager__row {
  min-width: 0;
  border-radius: var(--radius-control);
}

.session-manager__row.is-expanded {
  background: var(--color-bg-subtle);
}

.session-manager__row-line {
  display: grid;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--space-1) var(--space-2);
  padding: var(--space-2);
}

.session-manager__row:not(:last-child) {
  border-bottom: var(--border-width) solid var(--color-border-subtle);
}

.session-manager__row:hover,
.session-manager__row:focus-within { background: var(--color-bg-subtle); }

.session-manager__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-2);
  grid-column: 1;
}

.session-manager__name-cell {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 6px;
}

.session-manager__name {
  min-width: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-medium);
  overflow-wrap: anywhere;
}

.session-manager__tag {
  flex: none;
  padding: 0 6px;
  border-radius: var(--radius-tag);
  background: var(--color-bg-selected);
  color: var(--color-accent);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: 18px;
}

.session-manager__term,
.session-manager__date {
  overflow: hidden;
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-manager__term {
  text-align: center;
}

.session-manager__date {
  font-variant-numeric: tabular-nums;
  text-align: end;
}

.session-manager__state {
  overflow: hidden;
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
  text-align: end;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-manager__state[data-tone='done'] { color: var(--color-success); }
.session-manager__state[data-tone='run'] { color: var(--color-accent-active); }
.session-manager__state[data-tone='danger'] { color: var(--color-danger); }

/* 恒占三个共用小号图标按钮及两个间距：当前行少一个“设为当前”按钮时其余按钮仍右对齐原位 */
.session-manager__actions {
  grid-column: 2;
  grid-row: 1 / 3;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 2px;
}

.session-manager__rename {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-2);
}

.session-manager__rename-input { min-width: 0; flex: 1; }

.session-manager__row-error {
  padding: 0 8px 4px;
  color: var(--color-danger);
  font-size: var(--font-size-caption);
}

.session-manager__detail {
  display: grid;
  gap: 6px;
  padding: 2px 8px 10px;
}

.session-manager__detail-line {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}

.session-manager__detail-danger {
  color: var(--color-danger);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-medium);
}

.session-manager__detail-blocked,
.session-manager__detail-error {
  color: var(--color-danger);
  font-size: var(--font-size-caption);
}

.session-manager__detail-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}

</style>
