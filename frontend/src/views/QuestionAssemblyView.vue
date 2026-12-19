<script setup lang="ts">
import { vContentChange, vTabIndicator } from '../lib/utils'
import { FileOutput, LibraryBig, Undo2, UsersRound } from '@lucide/vue'
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import AppButton from '../components/design-system/AppButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import { provideAssemblyEdits } from '../components/question-assembly/assembly-edits'
import { useAssemblyStore } from '../stores/assembly'
import { useJobStore } from '../stores/jobs'
import '../styles/question-bank.css'
import '../styles/question-assembly.css'
const ClassPaperSettings = defineAsyncComponent(() => import('../components/question-assembly/ClassPaperSettings.vue'))
const PrintWorkspace = defineAsyncComponent(() => import('../components/question-assembly/PrintWorkspace.vue'))
const classSettingsOpen = ref(false)
const AssemblyAssistantPanel = defineAsyncComponent(() => import('../components/question-assembly/AssemblyAssistantPanel.vue'))
const route = useRoute() as ReturnType<typeof useRoute> | undefined
const router = useRouter() as ReturnType<typeof useRouter> | undefined
const assembly = useAssemblyStore()
const { undoLabel, undo } = provideAssemblyEdits()
const jobs = useJobStore()
const localMode = ref<'assistant' | 'edit'>('edit')
const mode = computed(() => route ? (route.query.mode === 'assistant' ? 'assistant' : 'edit') : localMode.value)
const initialSkill = computed(() => typeof route?.query.skill === 'string' ? route.query.skill : '')
const visitedAssistant = ref(false)
watch(mode, value => { if (value === 'assistant') visitedAssistant.value = true }, { immediate: true })
function setMode(next: 'assistant' | 'edit') {
  if (router && route) void router.replace({ query: { ...route.query, mode: next, skill: undefined } })
  else localMode.value = next
}
if (assembly.loadState === 'idle') void assembly.load()
onMounted(() => { void jobs.initialize() })
</script>
<template>
  <section class="assembly is-workspace-wide">
    <PageHeader title="组卷篮">
      <template #meta>
        <span class="assembly-draft-status" aria-live="polite" aria-atomic="true">
          <template v-if="assembly.loadState === 'ready' || assembly.loadState === 'empty'">
            {{ assembly.selectedQuestionCount }} 题
            <span v-if="assembly.saveState === 'error' || assembly.saveState === 'conflict'" class="assembly-save-error"> · 未保存</span>
            <span v-else-if="assembly.saveState === 'saving'" :class="{ 'sr-only': mode === 'assistant' }"> · 正在保存…</span>
          </template>
        </span>
        <AppButton v-if="undoLabel && mode === 'assistant'" variant="ghost" size="small" @click="undo">
          <template #leading><Undo2 :size="15" aria-hidden="true" /></template>撤销{{ undoLabel }}
        </AppButton>
      </template>
      <template #navigation>
        <nav v-tab-indicator="mode" class="page-tabs" aria-label="组卷流程">
          <button type="button" :class="{ 'is-active': mode === 'edit' }" :aria-current="mode === 'edit' ? 'page' : undefined" @click="setMode('edit')"><FileOutput :size="15" :stroke-width="2" aria-hidden="true" /><span>整理与出卷</span></button>
          <button type="button" :class="{ 'is-active': mode === 'assistant' }" :aria-current="mode === 'assistant' ? 'page' : undefined" @click="setMode('assistant')"><UsersRound :size="15" :stroke-width="2" aria-hidden="true" /><span>班级组卷</span></button>
        </nav>
      </template>
      <template #actions>
        <AppButton v-if="mode === 'assistant' || assembly.draft.practice_rules" variant="secondary" size="small"
          @click="classSettingsOpen = true">班级出卷设置</AppButton>
        <AppButton variant="secondary" size="small" :as="RouterLink" :to="{ path: '/question-bank', query: { tab: 'tag' } }"><template #leading><LibraryBig :size="15" :stroke-width="2" aria-hidden="true" /></template>去题库选题</AppButton>
      </template>
    </PageHeader>
    <div v-content-change="mode" class="qb-workspace" :class="{ 'assembly-print-host': mode === 'edit' }">
      <StatePanel v-if="assembly.loadState === 'error'" kind="error" title="组卷篮暂时无法读取"
        retry-label="重新读取" @retry="assembly.load()" />
      <StatePanel v-else-if="assembly.loadState === 'loading' || assembly.loadState === 'idle'"
        kind="loading" title="正在读取组卷篮…" />
      <template v-else>
        <AssemblyAssistantPanel v-if="visitedAssistant" v-show="mode === 'assistant'"
          :active="mode === 'assistant'" :initial-skill="initialSkill" @edit="setMode('edit')" @rules="classSettingsOpen = true" />
        <PrintWorkspace v-if="mode === 'edit'" />
        <ClassPaperSettings v-if="classSettingsOpen" @close="classSettingsOpen = false" />
      </template>
    </div>
  </section>
</template>
