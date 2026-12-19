import { computed, onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'

type Side = 'left' | 'right'
type Point = { x: number; y: number }
type Part = 'bar' | 'panel' | 'cards'
const clamp = (value: number, max: number) => Math.max(8, Math.min(max - 8, value))
const translate = (p: Point) => ({ left: Math.round(p.x) + 'px', top: Math.round(p.y) + 'px' })

export function useDockPosition(basket: Ref<boolean>, panelOpen: Ref<boolean>) {
  const root = ref<HTMLElement>()
  const bar = ref<HTMLElement>()
  const panel = ref<HTMLElement>()
  const cards = ref<HTMLElement>()
  const side = ref<Side | null>('right')
  const snap = ref<Side | null>(null)
  const anchor = ref<number>()
  const floating = ref<Point>()
  const notice = ref<Point>()
  const heldPanel = ref<Point>()
  const width = ref(0)
  const height = ref(0)
  const barSize = ref({ w: 0, h: 0 })
  const panelHeight = ref(0)
  const noticeSize = ref({ w: 0, h: 0 })

  // All coordinates are relative to the workspace grid cell, outside the navigation.
  function measure() {
    const host = root.value
    if (!host) return
    // 隐藏状态下无需强制工作区排版。浮条、面板或通知出现时会收到尺寸变更。
    if (!panelOpen.value && bar.value?.style.display === 'none' && !cards.value?.childElementCount) return
    width.value = host.clientWidth
    const rect = host.getBoundingClientRect()
    let bottom = rect.bottom
    for (const el of document.querySelectorAll('.review-batch-actions, .review-scoring-inspector__footer, .review-feedback-toast, .config-editor__save-bar')) {
      const box = el.getBoundingClientRect()
      if (box.height && box.top > rect.top + 300 && box.bottom > rect.bottom - 240) bottom = Math.min(bottom, box.top)
    }
    height.value = bottom - rect.top
    barSize.value = { w: bar.value?.offsetWidth ?? 0, h: bar.value?.offsetHeight ?? 0 }
    panelHeight.value = panel.value?.offsetHeight ?? 0
    noticeSize.value = { w: cards.value?.offsetWidth ?? 0, h: cards.value?.offsetHeight ?? 0 }
  }
  let observer: ResizeObserver
  let mutations: MutationObserver
  let frame = 0
  function schedule() {
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; measure() })
  }
  onMounted(() => {
    observer = new ResizeObserver(measure)
    for (const el of [root.value, bar.value, panel.value, cards.value]) if (el) observer.observe(el)
    mutations = new MutationObserver(schedule)
    const workspace = document.getElementById('main-workspace')
    if (workspace) mutations.observe(workspace, { childList: true, subtree: true })
    window.addEventListener('scroll', schedule, true)
    // ResizeObserver 会在第一次绘制前给出尺寸，挂载中强制排版会阻塞工作区。
  })
  watch([side, panelOpen, basket], measure, { flush: 'post' })
  onBeforeUnmount(() => {
    observer?.disconnect()
    mutations?.disconnect()
    window.removeEventListener('scroll', schedule, true)
    cancelAnimationFrame(frame)
  })

  const layout = computed(() => {
    const W = width.value, H = height.value
    const { w, h } = barSize.value
    const left = side.value === 'left'
    let x = side.value ? (left ? 0 : W - w) : clamp(floating.value?.x ?? W - w - 66, W - w)
    let y = clamp(side.value ? (anchor.value ?? H * 0.47) - h / 2 : floating.value?.y ?? H - h - 18, H - h)
    const pw = Math.min(basket.value ? 628 : 410, W - (side.value ? w + 18 : 16))
    const ph = panelHeight.value
    let px = left ? w + 10 : W - w - pw - 10
    let py = clamp(y + (h - ph) / 2, H - ph)
    if (!side.value && panelOpen.value) {
      px = clamp(x + w / 2 > W / 2 ? x + w - pw : x, W - pw)
      if (heldPanel.value) {
        px = clamp(heldPanel.value.x, W - pw)
        py = clamp(heldPanel.value.y, H - ph - h - 10)
        x = clamp(px + pw - w, W - w)
        y = py + ph + 10
      } else if (y >= ph + 18) py = y - ph - 10
      else if (H - y - h >= ph + 18) py = y + h + 10
      else if (x >= pw + 18) px = x - pw - 10
      else if (W - x - w >= pw + 18) px = x + w + 10
      else {
        y = y + h / 2 > H / 2 ? H - h - 8 : 8
        py = y === 8 ? y + h + 10 : y - ph - 10
      }
    }
    const { w: cw, h: ch } = noticeSize.value
    let cx = notice.value?.x ?? (w ? (side.value ? (left ? w + 10 : W - w - cw - 10) : x + w - cw) : W - cw - 18)
    let cy = notice.value?.y ?? (w ? (side.value ? y + (h - ch) / 2 : y - ch - 10) : H - ch - 16)
    cx = clamp(cx, W - cw)
    cy = clamp(cy, H - ch)
    if (w && cx < x + w && cx + cw > x && cy < y + h && cy + ch > y) {
      if (y > ch + 18) cy = y - ch - 10
      else if (H - y - h > ch + 18) cy = y + h + 10
      else cx = x > cw + 10 ? x - cw - 10 : x + w + 10
    }
    return {
      bar: { ...translate({ x, y }), maxHeight: H - 16 + 'px' },
      panel: { ...translate({ x: px, y: py }), width: pw + 'px',
        maxHeight: Math.min(basket.value ? 775 : 640, H - (side.value ? 16 : h + 26)) + 'px' },
      cards: { ...translate({ x: cx, y: cy }), maxHeight: H - 16 + 'px' },
    }
  })

  let drag: { id: number; part: Part; origin: Side | null; start: Point; pos: Point; h: number } | undefined
  const moving = ref(false)
  let blockClick = false
  function begin(event: PointerEvent, part: Part) {
    blockClick = false
    if (!event.isPrimary || event.button !== 0 || !(event.target instanceof Element)) return
    if (part !== 'bar' && event.target.closest('button,a,input,select,textarea')) return
    const el = part === 'panel' ? panel.value : part === 'cards' ? cards.value : bar.value
    if (!el) return
    drag = { id: event.pointerId, part, origin: side.value, start: { x: event.clientX, y: event.clientY },
      pos: { x: el.offsetLeft, y: el.offsetTop }, h: el.offsetHeight }
    const handle = event.target.closest('button') ?? event.currentTarget
    if (handle instanceof Element) handle.setPointerCapture(event.pointerId)
  }
  function move(event: PointerEvent) {
    if (!drag || drag.id !== event.pointerId || !root.value) return
    const dx = event.clientX - drag.start.x, dy = event.clientY - drag.start.y
    if (!moving.value && Math.hypot(dx, dy) < 5) return
    moving.value = true
    const pos = { x: drag.pos.x + dx, y: drag.pos.y + dy }
    if (drag.part === 'cards') { notice.value = pos; return }
    const rect = root.value.getBoundingClientRect()
    const x = event.clientX - rect.left, y = event.clientY - rect.top
    const keep = drag.part === 'bar' && drag.origin && (drag.origin === 'left' ? x < 72 : rect.width - x < 72)
    snap.value = keep ? drag.origin : x < 40 ? 'left' : rect.width - x < 40 ? 'right' : null
    side.value = keep ? drag.origin : null
    if (keep) anchor.value = pos.y + drag.h / 2
    else if (drag.part === 'panel') heldPanel.value = pos
    else floating.value = drag.origin ? { x: x - barSize.value.w / 2, y: y - barSize.value.h / 2 } : pos
  }
  function end(event: PointerEvent) {
    if (!drag || event.pointerId !== drag.id) return
    if (moving.value && drag.part !== 'cards') {
      if (heldPanel.value && bar.value) floating.value = { x: bar.value.offsetLeft, y: bar.value.offsetTop }
      if (snap.value && !side.value) anchor.value = event.clientY - (root.value?.getBoundingClientRect().top ?? 0)
      side.value = snap.value
    }
    blockClick = moving.value
    if (blockClick) setTimeout(() => { blockClick = false }, 0)
    moving.value = false
    heldPanel.value = undefined
    snap.value = null
    drag = undefined
  }
  function preventDragClick(event: MouseEvent) {
    if (blockClick && event.detail) { event.preventDefault(); event.stopPropagation() }
    blockClick = false
  }
  function togglePosition() {
    if (side.value) {
      floating.value = { x: side.value === 'left' ? 68 : width.value - 410, y: height.value - 84 }
      side.value = null
    } else {
      side.value = (bar.value?.offsetLeft ?? 0) + barSize.value.w / 2 < width.value / 2 ? 'left' : 'right'
      anchor.value = undefined
    }
  }
  return { root, bar, panel, cards, side, layout, snap, moving, begin, move, end, preventDragClick, togglePosition }
}
