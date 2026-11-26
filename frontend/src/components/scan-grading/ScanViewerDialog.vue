<script setup lang="ts">
import { onBeforeUnmount, onMounted } from 'vue'

import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StudentMatchSelect from './StudentMatchSelect.vue'
import type { ScanPreflightController } from './useScanPreflight'

const props = defineProps<{ recon: ScanPreflightController }>()

const {
  store,
  selectedStudents,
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

function onWindowKeydown(event: KeyboardEvent): void {
  if (!activeViewerTarget.value) return
  if (event.key === 'Escape') closeViewer()
  if (event.key === 'ArrowLeft') moveViewer(-1)
  if (event.key === 'ArrowRight') moveViewer(1)
}

onMounted(() => {
  window.addEventListener('keydown', onWindowKeydown)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onWindowKeydown)
})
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
          <span>原卷核对</span>
          <h2 id="scan-viewer-title">{{ activeViewerTarget.title }}</h2>
        </div><AppIconButton label="关闭原卷大图" @click="closeViewer" icon="close" />
      </header>
      <div class="scan-viewer__toolbar" aria-label="原卷查看工具">
        <AppButton type="button" :disabled="activeViewerIndex <= 0" variant="secondary" size="small" @click="moveViewer(-1)">上一份</AppButton>
        <button type="button" :aria-pressed="viewerSide === 'front'" @click="setViewerSide('front')">正面</button>
        <button type="button" :disabled="!activeViewerTarget.backUrl" :aria-pressed="viewerSide === 'back'" @click="setViewerSide('back')">反面</button>
        <AppButton type="button" variant="secondary" size="small" @click="changeViewerZoom(-0.25)">缩小</AppButton>
        <span>{{ Math.round(viewerZoom * 100) }}%</span>
        <AppButton type="button" variant="secondary" size="small" @click="changeViewerZoom(0.25)">放大</AppButton>
        <AppButton type="button" :disabled="activeViewerIndex >= viewerTargets.length - 1" variant="secondary" size="small" @click="moveViewer(1)">下一份</AppButton>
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
          <img
            :src="activeViewerUrl"
            :alt="`${activeViewerTarget.title}${viewerSide === 'front' ? '正面' : '反面'}整页原卷`"
            :style="{ width: `${viewerZoom * 100}%` }"
          >
        </div>
        <aside v-if="!activeViewerTarget.assignmentLocked" class="scan-viewer__decision">
          <span>识别结果</span>
          <strong>{{ activeViewerTarget.detectedName }}</strong>
          <small>{{ activeViewerTarget.title }}</small>
          <StudentMatchSelect
            v-model="selectedStudents[activeViewerTarget.targetId]"
            :students="store.students"
            placeholder="姓名、学号或拼音"
            aria-label="为当前原卷选择学生"
            @keydown.left.stop
            @keydown.right.stop
          />
          <AppButton
            variant="primary"
            :disabled="!selectedStudents[activeViewerTarget.targetId] || !activeViewerTarget.backUrl || Boolean(store.busyAction)"
            @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'match')"
          >
            {{ activeViewerTarget.targetType === 'group' ? '确认归属' : '匹配为该学生' }}
          </AppButton>
          <AppButton variant="secondary" :disabled="Boolean(store.busyAction)" @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'invalid')">标记无效</AppButton>
          <AppButton variant="ghost" :disabled="Boolean(store.busyAction)" @click="saveDecision(activeViewerTarget.targetType, activeViewerTarget.targetId, 'pending')">稍后处理</AppButton>
          <p v-if="decisionFor(activeViewerTarget.targetType, activeViewerTarget.targetId)" class="scan-decision-state">
            {{ decisionStatus(decisionFor(activeViewerTarget.targetType, activeViewerTarget.targetId)) }}
          </p>
        </aside>
      </div>
    </template>
  </AppDialog>
</template>
