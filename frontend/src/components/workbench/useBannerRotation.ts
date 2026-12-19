import { computed, onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'

export function useBannerRotation(pages: Readonly<Ref<string[]>>, blocked: Readonly<Ref<boolean>>, initialPage?: string) {
  const root = ref<HTMLElement>()
  // 重新核对成绩时轮播会短暂只剩进度页。不要把这个占位页当成用户的选择。
  const selected = ref(initialPage)
  const index = computed(() => Math.max(0, pages.value.indexOf(selected.value ?? '')))
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)')
  const paused = ref(reduced.matches)
  const hover = ref(false)
  const active = ref(false)
  const visible = ref(!document.hidden)
  const inView = ref(true)
  const rotating = ref(false)
  const duration = 8000
  let observer: IntersectionObserver | undefined
  let timer: number | undefined
  let start = 0
  const elapsed = ref(0)
  function select(i: number) {
    selected.value = pages.value[i]
    elapsed.value = 0
    sync()
  }
  function sync() {
    window.clearTimeout(timer)
    rotating.value = !blocked.value && !paused.value && !hover.value && !active.value
      && visible.value && inView.value && pages.value.length > 1
    if (!rotating.value) {
      if (start) elapsed.value = Math.min(duration, elapsed.value + performance.now() - start)
      start = 0
      return
    }
    start = performance.now()
    timer = window.setTimeout(() => select((index.value + 1) % pages.value.length), duration - elapsed.value)
  }
  function focusChanged() {
    active.value = !!root.value?.querySelector(':focus-visible')
  }
  function visibility() { visible.value = !document.hidden }
  function motion() { paused.value = reduced.matches }
  watch(() => pages.value.join(), () => { elapsed.value = 0; sync() })
  watch([blocked, paused, hover, active, visible, inView], sync)
  onMounted(() => {
    document.addEventListener('visibilitychange', visibility)
    reduced.addEventListener('change', motion)
    if (root.value && 'IntersectionObserver' in window) {
      observer = new IntersectionObserver(entries => { inView.value = !!entries[0]?.isIntersecting })
      observer.observe(root.value)
    }
    sync()
  })
  onBeforeUnmount(() => {
    window.clearTimeout(timer)
    observer?.disconnect()
    document.removeEventListener('visibilitychange', visibility)
    reduced.removeEventListener('change', motion)
  })
  return { root, paused, hover, focusChanged, select, index, rotating, duration }
}
