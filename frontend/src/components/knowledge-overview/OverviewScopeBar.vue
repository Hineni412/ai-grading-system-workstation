<script setup lang="ts">
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import AppButton from '../design-system/AppButton.vue'
import { computed, onMounted, watch } from 'vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
withDefaults(defineProps<{ weakShareNote?: string }>(), {
  weakShareNote: '明显薄弱占比 = 明显薄弱人数 ÷ 该项有证据学生人数。',
})
const curriculum = useCurriculumScopeStore()
const store = useMasteryOverviewStore()
const classes = computed(() => [...new Set(store.students.map(s => s.class_name?.trim()).filter((s): s is string => !!s))]
  .sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true })))
onMounted(() => { if (curriculum.loadState === 'ready') store.activate(curriculum.selectedVolumeId) })
watch([() => curriculum.loadState, () => curriculum.selectedVolumeId], () => {
  if (curriculum.loadState === 'ready') store.activate(curriculum.selectedVolumeId)
})
</script>
<template>
  <div class="knowledge-overview-scope-bar" role="group" aria-label="学生范围">
    <strong>{{ curriculum.selectedVolume?.label || '教学学期' }}</strong>
    <span>本学期 {{ store.overview?.exam_scope.sessions.length ?? '—' }} 场考试 + 已发布训练</span>
    <slot name="scope-status">
      <template v-if="store.loadState !== 'stale-error' && (store.publicationPending || store.keyStepPublicationPending)">
        <span role="status">{{ store.publicationPending ? '当前显示上次学情' : store.keyStepStats ? '关键步骤显示上次结果' : '等待关键步骤统计发布' }}</span>
        <AppButton variant="secondary" size="small" :disabled="store.loadState === 'loading' || store.keyStepState === 'loading'" @click="store.refresh(curriculum.selectedVolumeId)">更新学情</AppButton>
      </template>
    </slot>
    <AppClassFilter :model-value="store.scopeSelection" :classes="classes" all-value="all"
      aria-label="学情班级" @change="store.selectScope($event ?? 'all', curriculum.selectedVolumeId)" />
    <slot />
    <AppHelpTooltip class="overview-scope-definition" label="口径说明">
      <div>
        <p>有证据学生：该项有作答观测的学生，四档人数之和等于此数。</p>
        <p>{{ weakShareNote }}</p>
        <p>往届内容单列，不计入本册数字。</p>
      </div>
    </AppHelpTooltip>
  </div>
  <FeedbackBanner v-if="store.studentsError" role="alert" tone="error" description="班级和学生列表暂时无法读取。"
    action-label="重新加载筛选项" @action="store.loadStudents()" />
</template>
