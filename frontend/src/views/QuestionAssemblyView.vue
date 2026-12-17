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
const AssemblyEditorWorkspace = defineAsyncComponent(() => import('../components/question-bank/AssemblyEditorWorkspace.vue'))
const AssemblyAssistantPanel = defineAsyncComponent(() => import('../components/question-assembly/AssemblyAssistantPanel.vue'))
const route = useRoute() as ReturnType<typeof useRoute> | undefined
const router = useRouter() as ReturnType<typeof useRouter> | undefined
const assembly = useAssemblyStore()
const { undoLabel, undo } = provideAssemblyEdits()
const jobs = useJobStore()
const localMode = ref<'assistant' | 'edit'>('assistant')
const mode = computed(() => route ? (route.query.mode === 'edit' || route.query.mode === 'browse' ? 'edit' : 'assistant') : localMode.value)
const initialSkill = computed(() => typeof route?.query.skill === 'string' ? route.query.skill : '')
// 首次打开才加载。两栏分别保留选择、已展开的题目和滚动位置。
const visited = ref({ assistant: false, edit: false })
watch(mode, value => { visited.value[value] = true }, { immediate: true })
function setMode(next: 'assistant' | 'edit') {
  if (router && route) void router.replace({ query: { ...route.query, mode: next, rules: undefined } })
  else localMode.value = next
}
if (assembly.loadState === 'idle') void assembly.load()
onMounted(() => { void jobs.initialize() })
</script>
<template>
  <section class="assembly is-workspace-wide">
    <PageHeader title="组卷工作台">
      <template #meta>
        <span class="assembly-draft-status" aria-live="polite" aria-atomic="true">
          <template v-if="assembly.loadState === 'ready' || assembly.loadState === 'empty'">
            试卷篮 {{ assembly.selectedQuestionCount }} 题
            <span v-if="assembly.saveState === 'error' || assembly.saveState === 'conflict'" class="assembly-save-error"> · 未保存</span>
            <span v-else-if="assembly.saveState === 'saving'" :class="{ 'sr-only': mode === 'assistant' }"> · 正在保存…</span>
          </template>
        </span>
        <AppButton v-if="undoLabel" variant="ghost" size="small" @click="undo">
          <template #leading><Undo2 :size="15" aria-hidden="true" /></template>撤销{{ undoLabel }}
        </AppButton>
      </template>
      <template #navigation>
        <nav v-tab-indicator="mode" class="page-tabs" aria-label="组卷流程">
          <button type="button" :class="{ 'is-active': mode === 'assistant' }" :aria-current="mode === 'assistant' ? 'page' : undefined" @click="setMode('assistant')"><UsersRound :size="15" :stroke-width="2" aria-hidden="true" /><span>班级组卷</span></button>
          <button type="button" :class="{ 'is-active': mode === 'edit' }" :aria-current="mode === 'edit' ? 'page' : undefined" @click="setMode('edit')"><FileOutput :size="15" :stroke-width="2" aria-hidden="true" /><span>整理与出卷</span></button>
        </nav>
      </template>
      <template #actions><AppButton variant="secondary" size="small" :as="RouterLink" :to="{ path: '/question-bank', query: { tab: 'tag' } }"><template #leading><LibraryBig :size="15" :stroke-width="2" aria-hidden="true" /></template>去题库选题</AppButton></template>
    </PageHeader>
    <div v-content-change="mode" class="qb-workspace">
      <StatePanel v-if="assembly.loadState === 'error'" kind="error" title="试卷篮暂时无法读取"
        retry-label="重新读取" @retry="assembly.load()" />
      <StatePanel v-else-if="assembly.loadState === 'loading' || assembly.loadState === 'idle'"
        kind="loading" title="正在读取试卷篮…" />
      <template v-else>
        <AssemblyAssistantPanel v-if="visited.assistant" v-show="mode === 'assistant'"
          :active="mode === 'assistant'" :initial-skill="initialSkill" @edit="setMode('edit')" />
        <div v-if="visited.edit" v-show="mode === 'edit'" class="assembly-editor-host">
          <AssemblyEditorWorkspace @pick="setMode('assistant')" />
        </div>
      </template>
    </div>
  </section>
</template>
