import { computed, inject, provide, shallowRef, type InjectionKey } from 'vue'

import type { AssemblyDraft } from '../../api/assembly'
import { useAssemblyStore } from '../../stores/assembly'

// 只保留当前页面最近一次已保存的可逆操作。其他编辑、恢复记录和导出清篮都会替换草稿。
function createEdits() {
  const assembly = useAssemblyStore()
  const last = shallowRef<{ label: string; before: AssemblyDraft; after: AssemblyDraft } | null>(null)
  let sequence = 0
  const undoLabel = computed(() => last.value?.after === assembly.draft && assembly.saveState === 'idle'
    ? last.value.label : '')

  // 保存队列可能把连续修改合在一次请求中。若后面又改了标题、设置或整份试卷，
  // 不能用前一个操作的快照撤销这些修改。
  assembly.$onAction(({ name }) => {
    if (name === 'save' || name === 'saveClassDraft' || name === 'updateSettings' || name === 'restoreRecord') sequence++
  })

  async function edit(label: string, save: () => Promise<boolean>) {
    const before = assembly.draft
    last.value = null
    const pending = save()
    const token = ++sequence
    const ok = await pending
    if (ok && token === sequence && assembly.saveState === 'idle' && assembly.draft.revision !== before.revision) {
      last.value = { label, before, after: assembly.draft }
    }
    return ok
  }

  async function undo() {
    if (!last.value || !undoLabel.value) return false
    const { before } = last.value
    last.value = null
    // save 始终沿用当前修订号和冲突检查，不回写旧修订号。
    return assembly.save(before)
  }

  return { edit, undoLabel, undo }
}

const editsKey: InjectionKey<ReturnType<typeof createEdits>> = Symbol('assembly-edits')

export function provideAssemblyEdits() {
  const edits = createEdits()
  provide(editsKey, edits)
  return edits
}

// 从题库打开抽屉时，撤销仅在这次展开期间有效。
export function useAssemblyEdits() {
  return inject(editsKey, createEdits, true)
}
