import { inject, provide, ref, shallowRef, watch, type InjectionKey } from 'vue'

// 同一张图与它的评分栏共用状态。批量卡片、放大弹窗和不同小问互不影响。
function createFocus() {
  const active = ref<string | null>(null)
  const pinned = ref(false)
  const rail = shallowRef<HTMLElement | null>(null)
  function reset() {
    pinned.value = false
    active.value = null
  }
  function hover(key: string | null) {
    if (!pinned.value) active.value = key
  }
  function select(key: string) {
    if (pinned.value && active.value === key) return reset()
    active.value = key
    pinned.value = true
  }
  return { active, pinned, rail, hover, select, reset }
}

const focusKey: InjectionKey<ReturnType<typeof createFocus>> = Symbol('step focus')

export function useStepFocus() {
  return inject(focusKey, createFocus, true)
}

export function provideStepFocus(identity: () => string | null | undefined) {
  const focus = createFocus()
  provide(focusKey, focus)
  watch(identity, focus.reset, { flush: 'sync' })
  return focus
}
