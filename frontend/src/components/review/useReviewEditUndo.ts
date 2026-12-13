import { shallowRef, watch, type Ref } from 'vue'
import { useReviewDraftStore, type ReviewDraft } from '../../stores/review-drafts'

// 只保留当前答卷最近一次本地输入。给分会联动错因和沿用关系，需要一起还原。
export function useReviewEditUndo(current: Readonly<Ref<ReviewDraft | null | undefined>>) {
  const store = useReviewDraftStore()
  const previous = shallowRef<Pick<ReviewDraft, 'scoreText' | 'note' | 'stepScores'> | null>(null)
  let restoring = false
  watch(() => {
    const draft = current.value
    return draft && {
      draft, revision: draft.baseRevision, baseline: draft.baseStepsJson,
      scoreText: draft.scoreText, note: draft.note, stepScores: draft.stepScores,
    }
  }, (next, last) => {
    if (!last || !next || last.draft !== next.draft || last.revision !== next.revision
      || last.baseline !== next.baseline || !next.draft.dirty || restoring) {
      previous.value = null
    } else {
      // 草稿仓库每次更新都会生成新的步骤数组。
      previous.value = { scoreText: last.scoreText, note: last.note, stepScores: last.stepScores }
    }
    restoring = false
  })

  function undo(): void {
    const draft = current.value
    const before = previous.value
    if (!draft || !before || !draft.dirty) return
    restoring = true
    previous.value = null
    if (before.stepScores) store.updateSteps(draft.key, before.stepScores)
    else store.updateScore(draft.key, before.scoreText)
    if (before.note !== draft.note) store.updateNote(draft.key, before.note)
  }
  return { previous, undo }
}
