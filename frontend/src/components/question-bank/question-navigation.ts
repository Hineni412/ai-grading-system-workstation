import { moveNavigationFocus } from '../../lib/navigation-focus'

/** 仅用于同一组内切换阅读对象，不处理保存、提交或跨页跳转。 */
export function moveChoice(event: KeyboardEvent, axis: 'vertical' | 'horizontal' = 'vertical', activate = true) {
  const target = moveNavigationFocus(event, ':scope > button', { vertical: axis === 'vertical', wrap: false })
  if (activate) target?.click()
}

export interface ListPosition {
  top: number
  anchor?: { id: string; offset: number }
}

// 折叠题卡在屏幕外只占估算高度。仅记录 scrollTop 会让长卷往返时偏离数道题。
export function captureList(list?: HTMLElement | null): ListPosition {
  const position = { top: list?.scrollTop ?? 0 }
  if (!list || !position.top) return position
  const viewport = list.getBoundingClientRect()
  for (const card of list.querySelectorAll('.qb-question-card[id]')) {
    const bounds = card.getBoundingClientRect()
    if (bounds.bottom > viewport.top && bounds.top < viewport.bottom) {
      return { ...position, anchor: { id: card.id, offset: bounds.top - viewport.top } }
    }
  }
  return position
}

export function restoreList(list: HTMLElement | null | undefined, position: ListPosition) {
  if (!list) return
  const card = position.anchor && document.getElementById(position.anchor.id)
  if (!card || !position.anchor || !list.contains(card)) {
    list.scrollTop = position.top
    return
  }
  list.scrollTop += card.getBoundingClientRect().top - list.getBoundingClientRect().top - position.anchor.offset
}
