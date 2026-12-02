import type { InjectionKey, Ref } from 'vue'
import { useRouter } from 'vue-router'
import type { SessionKind } from '../api/sessions'
import { sessionRouteDefinition } from '../navigation'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { useSessionStore } from '../stores/session'
import { useConfirm } from './useConfirm'

export const examPickerKey: InjectionKey<Ref<boolean>> = Symbol('examPicker')

// The mounted lesson supplies its save action before a shell control changes the exam.
let saveActiveLesson: (() => Promise<boolean>) | undefined

export function registerReviewLessonSave(save: () => Promise<boolean>): () => void {
  saveActiveLesson = save
  return () => {
    if (saveActiveLesson === save) saveActiveLesson = undefined
  }
}

export function saveReviewLessonBeforeSwitch(): Promise<boolean> | undefined {
  return saveActiveLesson?.()
}

/* 考试选择与新建入口共用的受守卫切换：
   有待核对提交或未保存修改时阻止/确认；成功才切换两侧状态，考试配置页按需加载工作区。 */
export function useSessionSwitch() {
  const router = useRouter()
  const sessionStore = useSessionStore()
  const configStore = useConfigWorkspaceStore()
  const { confirm, alert } = useConfirm()
  let switching = false

  async function switchSession(nextSessionId: number | null): Promise<boolean> {
    if (switching) return false
    switching = true
    try {
      const currentSessionId = sessionStore.selectedSessionId
      const configSessionId = configStore.sessionId
      const changesSession = nextSessionId !== configSessionId
      if (changesSession && configStore.hasPendingSubmission) {
        const message = configStore.hasPendingEditorSave
          ? '请先回到考试配置，处理本次评分依据保存，再切换考试。'
          : '上一次上传或生成的结果仍在核对。为避免重复处理，请先回到考试配置完成核对，再切换考试。'
        await alert({ title: '请先完成核对', message })
        return false
      }
      let discardEditor = false
      if (changesSession && configStore.hasDirtyEditor) {
        discardEditor = await confirm({
          title: '切换考试？',
          message: '当前评分依据有未保存修改，切换考试会丢弃这些修改。',
          confirmLabel: '切换',
          danger: true,
        })
        if (!discardEditor) return false
      }
      const saveLesson = nextSessionId !== currentSessionId ? saveReviewLessonBeforeSwitch() : undefined
      if (saveLesson && !await saveLesson) return false
      if (sessionStore.selectedSessionId !== currentSessionId || configStore.sessionId !== configSessionId) return false
      if (!configStore.selectSession(nextSessionId, discardEditor)) return false
      sessionStore.selectSession(nextSessionId)
      return true
    } finally {
      switching = false
    }
  }

  async function startNewSession(kind: SessionKind = 'scan'): Promise<boolean> {
    if (!await switchSession(null)) return false
    await router.push({ path: sessionRouteDefinition.path, query: { kind } })
    return true
  }

  return { switchSession, startNewSession }
}
