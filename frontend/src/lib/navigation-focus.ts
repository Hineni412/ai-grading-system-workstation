// 页签在首尾循环；阅读列表停在边界，由调用者决定是否同步选择。
export function moveNavigationFocus(
  event: KeyboardEvent,
  selector: string,
  { vertical = false, wrap = true }: { vertical?: boolean; wrap?: boolean } = {},
): HTMLElement | undefined {
  if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
  const back = vertical ? 'ArrowUp' : 'ArrowLeft'
  const forward = vertical ? 'ArrowDown' : 'ArrowRight'
  if (![back, forward, 'Home', 'End'].includes(event.key)) return
  if (!(event.currentTarget instanceof HTMLElement) || !(event.target instanceof HTMLElement)) return
  const options = [...event.currentTarget.querySelectorAll<HTMLElement>(selector)]
    .filter(el => !el.matches(':disabled, [aria-disabled="true"]') && el.getClientRects().length)
  const index = options.indexOf(event.target)
  if (index === -1) return
  event.preventDefault()
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1
    : index + (event.key === forward ? 1 : -1)
  const target = options[wrap ? (next + options.length) % options.length : next]
  if (!target || target === event.target) return
  target.focus({ preventScroll: true })
  target.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  return target
}
