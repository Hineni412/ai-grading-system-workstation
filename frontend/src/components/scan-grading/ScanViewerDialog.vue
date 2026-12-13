<script setup lang="ts">
import { computed } from 'vue'
import { useEventListener } from '@vueuse/core'
import { RotateCcw } from '@lucide/vue'

import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StudentMatchSelect from './StudentMatchSelect.vue'
import ScanPaperImage from './ScanPaperImage.vue'
import type { ScanPreflightController } from './useScanPreflight'

const props = defineProps<{ recon: ScanPreflightController }>()

const {
  store,
  selectedStudents,
  assignedLabels,
  otherAssignedPapers,
  jumpToRow,
  selectedMatches,
  pickStudent,
  lastPick,
  undoPick,
  decisionNotice,
  decisionFailed,
  savingDecisionCount,
  viewerSide,
  viewerZoom,
  viewerCanvas,
  viewerTargets,
  activeViewerTarget,
  activeViewerIndex,
  activeViewerUrl,
  decisionFor,
  decisionStatus,
  saveDecision,
  closeViewer,
  moveViewer,
  setViewerSide,
  changeViewerZoom,
  beginViewerPan,
  moveViewerPan,
  endViewerPan,
} = props.recon

const disabled = computed(() => !store.canEditDecisions || Boolean(store.busyAction))
const assignedElsewhere = computed(() => activeViewerTarget.value
  ? otherAssignedPapers(activeViewerTarget.value.targetId) : [])
function checkAssignment() {
  if (!activeViewerTarget.value) return
  jumpToRow(activeViewerTarget.value.key)
  closeViewer()
}
function onViewerKeydown(event: KeyboardEvent): void {
  if (!activeViewerTarget.value || event.isComposing
    || event.altKey || event.metaKey || event.ctrlKey) return
  const target = event.target
  if (!(target instanceof Element) || (target !== document.body && !target.closest('.scan-viewer-dialog'))) return
  if (target.closest('.student-match-select [aria-expanded="true"]')) return
  if (event.key === 'Escape') { closeViewer(); return }
  if (event.defaultPrevented || target.closest('.student-match-select')) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  if (event.key === 'ArrowLeft') moveViewer(-1)
  if (event.key === 'ArrowRight') moveViewer(1)
}
// 翻到边界或还原宽度后按钮会禁用，焦点可能暂时回到 body。
useEventListener(window, 'keydown', onViewerKeydown)
</script>

<template>
  <AppDialog
    :open="Boolean(activeViewerTarget)"
    title="原卷核对"
    hide-header
    :dismissible="false"
    class="scan-viewer-dialog"
    @update:open="(value: boolean) => { if (!value) closeViewer() }"
  >
    <template v-if="activeViewerTarget">
      <header class="scan-viewer__header">
        <div>
          <span>原卷核对 · 全部答卷 {{ activeViewerIndex + 1 }} / {{ viewerTargets.length }}</span>
          <h2 id="scan-viewer-title" :title="activeViewerTarget.title" aria-live="polite">{{ activeViewerTarget.title }}</h2>
        </div><AppIconButton label="关闭原卷大图" @click="closeViewer" icon="close" />
      </header>
      <div class="scan-viewer__toolbar" aria-label="原卷查看工具">
        <AppButton :disabled="activeViewerIndex <= 0" size="small" title="上一份（←）" @click="moveViewer(-1)">上一份</AppButton>
        <AppButton :disabled="activeViewerIndex >= viewerTargets.length - 1" size="small" title="下一份（→）" @click="moveViewer(1)">下一份</AppButton>
        <div class="app-segmented" role="group" aria-label="正反面">
        <button type="button" :aria-pressed="viewerSide === 'front'" @click="setViewerSide('front')">正面</button>
        <button type="button" :disabled="!activeViewerTarget.backUrl" :aria-pressed="viewerSide === 'back'" @click="setViewerSide('back')">反面</button>
        </div>
        <AppButton :disabled="viewerZoom <= 0.75" size="small" @click="changeViewerZoom(-0.25)">缩小</AppButton>
        <span>{{ Math.round(viewerZoom * 100) }}%</span>
        <AppButton :disabled="viewerZoom >= 2.5" size="small" @click="changeViewerZoom(0.25)">放大</AppButton>
        <AppIconButton label="恢复原卷宽度" :icon="RotateCcw" size="small" :disabled="viewerZoom === 1"
          @click="viewerZoom = 1" />
      </div>
      <div class="scan-viewer__body">
        <div
          ref="viewerCanvas"
          class="scan-viewer__canvas"
          :data-pannable="viewerZoom > 1"
          @pointerdown="beginViewerPan"
          @pointermove="moveViewerPan"
          @pointerup="endViewerPan"
          @pointercancel="endViewerPan"
        >
          <ScanPaperImage :key="activeViewerUrl"
            :src="activeViewerUrl"
            :alt="`${activeViewerTarget.title}${viewerSide === 'front' ? '正面' : '反面'}整页原卷`"
            :zoom="viewerZoom"
          />
        </div>
        <aside v-if="!activeViewerTarget.assignmentLocked" class="scan-viewer__decision">
          <span>识别结果</span>
          <strong>{{ activeViewerTarget.detectedName }}</strong>
          <small v-if="!activeViewerTarget.backUrl">答卷缺少反面，无法匹配学生。</small>
          <StudentMatchSelect
            v-if="activeViewerTarget.backUrl"
            :key="activeViewerTarget.key"
            :model-value="selectedStudents[activeViewerTarget.targetId]"
            :assigned="assignedLabels"
            :disabled="disabled"
            @update:model-value="pickStudent(activeViewerTarget.targetId, $event)"
            :students="store.students"
            placeholder="姓名、学号或拼音"
            aria-label="为当前原卷选择学生"
            @keydown.left.stop
            @keydown.right.stop
          />
          <template v-if="assignedElsewhere.length">
            <small class="scan-match-conflict">这名学生已有答卷，请先核对归属。</small>
            <AppButton size="small" @click="checkAssignment">返回核对重复归属</AppButton>
          </template>
          <AppButton v-else-if="activeViewerTarget.backUrl"
            variant="primary"
            :disabled="!selectedStudents[activeViewerTarget.targetId] || disabled"
            @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'match')"
          >
            {{ activeViewerTarget.targetType === 'group' ? '确认归属' : '匹配为该学生' }}
          </AppButton>
          <AppButton variant="ghost" class="is-danger" :disabled="disabled" @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'invalid')">标记无效</AppButton>
          <AppButton variant="ghost" :disabled="disabled" @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'pending')">稍后处理</AppButton>
          <AppButton v-if="lastPick?.id === activeViewerTarget.targetId" variant="ghost" size="small" :disabled="disabled" @click="undoPick">撤销选人</AppButton>
          <small v-if="savingDecisionCount" role="status">正在保存…</small>
          <small v-else-if="decisionFailed" role="alert" class="scan-match-conflict">{{ decisionNotice }}</small>
          <small v-else-if="selectedMatches.some(pick => pick.target_id === activeViewerTarget?.targetId)" role="status">已选学生，尚未保存。</small>
          <p v-if="decisionFor(activeViewerTarget.targetType, activeViewerTarget.targetId)" class="scan-decision-state">
            {{ decisionStatus(decisionFor(activeViewerTarget.targetType, activeViewerTarget.targetId)) }}
          </p>
        </aside>
      </div>
    </template>
  </AppDialog>
</template>
