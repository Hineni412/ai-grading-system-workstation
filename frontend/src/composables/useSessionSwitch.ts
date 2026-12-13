import type { InjectionKey, Ref } from 'vue'
import { useRouter, type RouteLocationRaw } from 'vue-router'
import type { SessionKind } from '../api/sessions'
import {
  gradingRunRouteDefinition, reviewRouteDefinition, scoreImportRouteDefinition,
  sessionRouteDefinition, templateRegionRouteDefinition,
} from '../navigation'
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

interface SwitchOptions {
  destination?: RouteLocationRaw
  changingVolume?: boolean
}

/* 考试选择与新建入口共用的受守卫切换：
   有待核对提交或未保存修改时阻止/确认；成功才切换两侧状态，考试配置页按需加载工作区。 */
export function useSessionSwitch() {
  const router = useRouter()
  const sessionStore = useSessionStore()
  const configStore = useConfigWorkspaceStore()
  const { confirm, alert } = useConfirm()
  let switching = false

  // 这三页的内容由地址中的考试决定。先让当前页处理未保存内容，取消时保留原选择。
  function boundPage(nextId: number | null): RouteLocationRaw | undefined {
    const route = router.currentRoute.value
    if (!route.params.sessionId || Number(route.params.sessionId) === nextId) return
    if (route.name === templateRegionRouteDefinition.id) return sessionRouteDefinition.path
    if (route.name !== gradingRunRouteDefinition.id && route.name !== scoreImportRouteDefinition.id) return
    if (nextId === null) return reviewRouteDefinition.path
    const imported = sessionStore.sessions.find(item => item.id === nextId)?.kind === 'zhixue_import'
    return {
      name: imported ? scoreImportRouteDefinition.id : gradingRunRouteDefinition.id,
      params: { sessionId: nextId },
    }
  }

  async function switchSession(nextSessionId: number | null, options: SwitchOptions = {}): Promise<boolean> {
    if (switching) return false
    switching = true
    try {
      const currentSessionId = sessionStore.selectedSessionId
      const configSessionId = configStore.sessionId
      const isCurrent = () => sessionStore.selectedSessionId === currentSessionId && configStore.sessionId === configSessionId
        && (nextSessionId === null || sessionStore.sessions.some(session => session.id === nextSessionId))
      const action = options.changingVolume ? '切换教学学期' : '切换考试'
      const changesSession = nextSessionId !== configSessionId
      if (changesSession && configStore.hasPendingSubmission) {
        const message = configStore.hasPendingEditorSave
          ? `请先回到考试配置，处理本次评分依据保存，再${action}。`
          : `上一次上传或生成的结果仍在核对。为避免重复处理，请先回到考试配置完成核对，再${action}。`
        await alert({ title: '请先完成核对', message })
        return false
      }
      let discardEditor = false
      if (changesSession && configStore.hasDirtyEditor) {
        discardEditor = await confirm({
          title: `${action}？`,
          message: options.changingVolume
            ? '当前评分依据有未保存修改，切换教学学期会收起当前考试并丢弃这些修改。'
            : '当前评分依据有未保存修改，切换考试会丢弃这些修改。',
          confirmLabel: '切换',
          danger: true,
        })
        if (!discardEditor) return false
      }
      const saveLesson = nextSessionId !== currentSessionId ? saveReviewLessonBeforeSwitch() : undefined
      if (saveLesson && !await saveLesson) return false
      if (!isCurrent()) return false
      const destination = options.destination ?? boundPage(nextSessionId)
      if (destination && router.resolve(destination).fullPath !== router.currentRoute.value.fullPath) {
        const failure = options.destination ? await router.push(destination) : await router.replace(destination)
        if (failure || !isCurrent()) return false
      }
      if (!configStore.selectSession(nextSessionId, discardEditor)) return false
      sessionStore.selectSession(nextSessionId)
      return true
    } finally {
      switching = false
    }
  }

  async function startNewSession(kind: SessionKind = 'scan'): Promise<boolean> {
    return switchSession(null, { destination: { path: sessionRouteDefinition.path, query: { kind } } })
  }

  return { switchSession, startNewSession }
}
