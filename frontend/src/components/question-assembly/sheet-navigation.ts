import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch, type Ref } from 'vue'
import { preferredScrollBehavior } from '../../lib/utils'
import { SHEET_CHUNK_SIZE, type SheetSection } from './assembly-sheet'

export function useSheetNavigation(root: Ref<HTMLElement | null>, sections: Ref<SheetSection[]>) {
  const toolbar = ref<HTMLElement | null>(null)
  const offset = ref(0)
  const current = ref<number | null>(null)
  const rail = ref<HTMLElement | null>(null)
  const expanded = reactive(new Map<string, Set<number>>())
  const questions = computed(() => sections.value.flatMap(section => section.questions))
  const numbers = computed(() => new Map(questions.value.map((q, index) => [q.id, index + 1])))

  // 直接跳到很靠后的题号时，只展开目标所在的 20 题，不绘制中间的全部图文。
  const chunks = computed(() => sections.value.map(section => {
    const ranges: Array<{ start: number; end: number; shown: boolean }> = []
    for (let start = 0; start < section.questions.length; start += SHEET_CHUNK_SIZE) {
      const end = Math.min(section.questions.length, start + SHEET_CHUNK_SIZE)
      const shown = !start || !!expanded.get(section.id)?.has(start)
      const last = ranges.at(-1)
      if (last && last.shown === shown) last.end = end
      else ranges.push({ start, end, shown })
    }
    return { ...section, ranges }
  }))
  function reveal(id: number) {
    for (const section of sections.value) {
      const index = section.questions.findIndex(q => q.id === id)
      if (index < 0) continue
      if (index < SHEET_CHUNK_SIZE) return
      if (!expanded.has(section.id)) expanded.set(section.id, new Set())
      expanded.get(section.id)?.add(Math.floor(index / SHEET_CHUNK_SIZE) * SHEET_CHUNK_SIZE)
      return
    }
  }

  let parent: HTMLElement | null = null
  let observer: ResizeObserver | null = null
  let frame = 0
  let requested: number | null = null
  let readingPosition: { id: number; top: number } | null = null
  function chip(id: number) {
    return rail.value?.querySelector<HTMLButtonElement>(`[data-chip="${id}"]`)
  }
  function question(id: number) {
    return root.value?.querySelector<HTMLElement>(`.aps-q[data-qid="${id}"]`)
  }
  // 题目信息和教师答案会同时改变当前题之前的多道题高度。
  // 在尺寸变化时补回相对位移，教师主动滚动或重新定位即释放。
  function preservePosition() {
    if (!parent?.clientHeight || !parent.scrollTop || !current.value) return
    const target = question(current.value)
    if (!target) return
    readingPosition = { id: current.value, top: target.getBoundingClientRect().top - parent.getBoundingClientRect().top }
    requested = current.value
    schedule()
  }
  function revealChip(id: number) {
    const list = rail.value
    const item = chip(id)
    if (!list || !item) return
    const top = item.offsetTop - 4
    const bottom = top + item.offsetHeight + 8
    if (top < list.scrollTop) list.scrollTop = top
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight
  }
  function updateCurrent() {
    if (!parent?.clientHeight || !root.value) return
    offset.value = toolbar.value?.offsetHeight ?? 0
    const bounds = parent.getBoundingClientRect()
    if (readingPosition) {
      const target = question(readingPosition.id)
      if (target) {
        const delta = target.getBoundingClientRect().top - bounds.top - readingPosition.top
        if (Math.abs(delta) >= 1) parent.scrollTop += delta
      }
    }
    const top = bounds.top + offset.value + 1
    const pinned = requested && question(requested)?.getBoundingClientRect()
    if (pinned && pinned.top < bounds.bottom && pinned.bottom > top) {
      current.value = requested
      return
    }
    const first = Array.from(root.value.querySelectorAll<HTMLElement>('.aps-q'))
      .find(el => el.getBoundingClientRect().bottom > top)
    const id = first ? Number(first.dataset.qid) : questions.value.at(-1)?.id ?? null
    if (id === current.value) return
    current.value = id
    if (id && !rail.value?.contains(document.activeElement)) revealChip(id)
  }
  function schedule() {
    cancelAnimationFrame(frame)
    frame = requestAnimationFrame(updateCurrent)
  }
  function manualScroll() {
    requested = null
    readingPosition = null
  }

  async function jump(id: number, focus: 'rail' | 'tools' | 'none' = 'none') {
    readingPosition = null
    requested = id
    reveal(id)
    await nextTick()
    const target = question(id)
    if (!target || !parent) return
    current.value = id
    if (focus === 'rail') chip(id)?.focus({ preventScroll: true })
    if (focus === 'tools') target.querySelector('summary')?.focus({ preventScroll: true })
    revealChip(id)
    const delta = target.getBoundingClientRect().top - parent.getBoundingClientRect().top - (toolbar.value?.offsetHeight ?? 0)
    parent.scrollBy({ top: delta, behavior: preferredScrollBehavior() })
  }
  function navigate(event: KeyboardEvent, id: number) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    const index = (numbers.value.get(id) ?? 1) - 1
    const keys: Record<string, number> = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: questions.value.length - 1 }
    const next = keys[event.key]
    if (next === undefined) return
    event.preventDefault()
    const target = questions.value[next]
    if (target) void jump(target.id, 'rail')
  }
  onMounted(() => {
    parent = root.value?.closest<HTMLElement>('.assembly-paper__body, .assembly-basket__scroll') ?? null
    parent?.addEventListener('scroll', schedule, { passive: true })
    parent?.addEventListener('wheel', manualScroll, { passive: true })
    parent?.addEventListener('pointerdown', manualScroll)
    parent?.addEventListener('keydown', manualScroll, true)
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(schedule)
      if (root.value) observer.observe(root.value)
      if (parent) observer.observe(parent)
    }
    schedule()
  })
  watch(toolbar, (el, old) => {
    if (old) observer?.unobserve(old)
    if (el) observer?.observe(el)
    schedule()
  }, { flush: 'post' })
  watch(questions, schedule, { flush: 'post' })
  watch(() => questions.value.map(item => item.id).join(','), manualScroll)
  onBeforeUnmount(() => {
    parent?.removeEventListener('scroll', schedule)
    parent?.removeEventListener('wheel', manualScroll)
    parent?.removeEventListener('pointerdown', manualScroll)
    parent?.removeEventListener('keydown', manualScroll, true)
    observer?.disconnect()
    cancelAnimationFrame(frame)
  })
  return { current, toolbar, rail, offset, numbers, questions, chunks, jump, navigate, reveal, question, preservePosition }
}
