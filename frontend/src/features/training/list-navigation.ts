import { moveNavigationFocus } from '../../lib/navigation-focus'

// 不重复点击已选或已展开的行，避免收起正在阅读的内容。
export function moveInList(event: KeyboardEvent, selector: string, activate = true) {
  const next = moveNavigationFocus(event, selector, { vertical: true, wrap: false })
  if (activate && next && !next.matches('[aria-pressed="true"], [aria-expanded="true"]')) next.click()
}
