import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'
import type { ConfigEditorEdit, saveConfigEditor, fetchConfigEditor } from '../../../api/config-workspace'
import { useConfigWorkspaceStore } from '../../../stores/config-workspace'

export function useScoreAutosave(enabled: Ref<boolean>, saver: typeof saveConfigEditor, loader: typeof fetchConfigEditor) {
  const store = useConfigWorkspaceStore()
  const pending = ref(false)
  const revision = ref(store.editor?.revision)
  const scores = computed(() => store.editorEdits.some(e => typeof e.score === 'number'))
  const canSave = computed(() => enabled.value && !store.hasPendingSubmission && !store.editorCommands.length
    && !store.editorEdits.some(e => e.suggested_score)
    && !['conflict', 'failure', 'newer_revision'].includes(store.saveStatus))
  let timer: ReturnType<typeof setTimeout> | undefined
  let running: Promise<void> | undefined
  let generation = 0

  watch([() => store.sessionId, () => store.editor?.revision], ([id, version], [previous]) => {
    if (id === previous && version && version === store.lastScoreRevision) return
    revision.value = version
    pending.value = false
    generation++
    clearTimeout(timer)
  }, { flush: 'sync' })

  async function flush(): Promise<boolean> {
    clearTimeout(timer)
    const version = generation
    if (running) await running
    if (version !== generation) return false
    if (!pending.value || !scores.value) return !store.hasPendingEditorSave
    if (!canSave.value) return false
    pending.value = false
    running = store.saveEditorChanges(saver, loader, true)
    try { await running } finally { running = undefined }
    if (version !== generation || store.hasPendingEditorSave) return false
    if (!['success', 'unchanged'].includes(store.saveStatus)) return false
    if (pending.value && scores.value) return flush()
    return !scores.value
  }

  function schedule() {
    clearTimeout(timer)
    if (pending.value && scores.value && canSave.value) timer = setTimeout(() => void flush(), 550)
  }
  watch(canSave, schedule)
  function edit(change: ConfigEditorEdit) {
    store.updateEditor(change)
    if (typeof change.score !== 'number') return
    pending.value = scores.value
    schedule()
  }
  onScopeDispose(() => { clearTimeout(timer); generation++ })
  const status = computed(() => {
    if (store.autoSavingScores) return '正在保存分值…'
    if (!enabled.value || store.editorCommands.length || !canSave.value) return ''
    if (pending.value && scores.value) return '分值待自动保存'
    return store.editor?.revision === store.lastScoreRevision ? '分值已自动保存' : '手动改分自动保存'
  })
  return { revision, pending, flush, edit, status }
}
