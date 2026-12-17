import type { FunctionDirective } from 'vue'
import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function preferredScrollBehavior(): ScrollBehavior {
  return window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches ? 'smooth' : 'instant'
}

export function restoreOverlayFocus(event: Event, opener: HTMLElement | null) {
  if (event.defaultPrevented || !opener?.isConnected) return
  const active = document.activeElement
  if (active !== document.body && !(event.target instanceof Node && event.target.contains(active))) return
  event.preventDefault()
  opener.focus({ preventScroll: true })
}

// 翻页或换对象时只提示正文已更新，保留输入焦点、滚动容器和组件实例。
const contentChanges = new WeakMap<HTMLElement, Animation>()
export const vContentChange: FunctionDirective<HTMLElement> = (element, { value, oldValue }) => {
  if (value === oldValue || oldValue === undefined || !element.animate
    || !window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches) return
  contentChanges.get(element)?.cancel()
  const duration = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--duration-fast'))
  if (!(duration > 0)) return
  contentChanges.set(element, element.animate([{ opacity: 0.92 }, { opacity: 1 }], { id: 'content-change', duration, easing: 'ease-out' }))
}

// 指示线挂在当前页签上，窗口、文字或栏宽改变时由页签直接定位。
export function positionTabIndicator(bar: HTMLElement, previous?: DOMRect) {
  const tab = bar.querySelector<HTMLElement>(':scope > .is-active')
  const line = bar.querySelector<HTMLElement>('.page-tab-line') ?? document.createElement('span')
  if (!tab || line.parentElement === tab) return
  const from = previous ?? (line.isConnected ? line.getBoundingClientRect() : null)
  line.className = 'page-tab-line'
  line.setAttribute('aria-hidden', 'true')
  line.style.transition = 'none'
  line.style.transform = ''
  tab.append(line)
  if (from?.width && window.matchMedia?.('(prefers-reduced-motion: no-preference)').matches) {
    const to = tab.getBoundingClientRect()
    if (!to.width) { line.style.transition = ''; return }
    line.style.transform = `translateX(${from.left - to.left}px) scaleX(${from.width / to.width})`
    // 提交起点后只过渡装饰线，连续改选从屏幕上当前的位置接续。
    line.getBoundingClientRect()
  }
  line.style.transition = ''
  line.style.transform = ''
}

export const vTabIndicator: FunctionDirective<HTMLElement, string> = (bar, { value, oldValue }) => {
  if (value === oldValue) return
  if (oldValue === undefined) positionTabIndicator(bar)
  else requestAnimationFrame(() => { if (bar.isConnected) positionTabIndicator(bar) })
}

// 小数难度归入最近的整数档（半上取整）：6.4→6、6.5→7、7.5→8、10.0→10。
// 只用于“属于哪一级”的分类/配色；范围比较一律直接用原始小数。
export function difficultyLevel(value: unknown): number | null {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed < 1 || parsed > 10) return null
  return Math.floor(parsed + 0.5)
}

// 原生题框入口和普通页面共用弹层归属，选项留在所属弹窗内。
export function attachControlPopup(trigger?: HTMLElement): HTMLElement {
  return trigger?.closest<HTMLElement>('[role="dialog"], .exam-switcher-popover') ?? document.body
}

// 浮层外框跟随触发控件，内部内容在同一宽度内排版，不按最长选项撑宽。
export const controlPopupProps = {
  overlayStyle: (trigger: HTMLElement) => ({ width: `${trigger.getBoundingClientRect().width}px` }),
  overlayInnerStyle: { width: '100%', minWidth: 0, maxWidth: '100%' },
}

// 把选择框的字段属性交给实际输入，保留原有标签关联和键盘顺序。
export function syncSelectInput(element: HTMLElement, attributes: Record<string, unknown>) {
  const input = element.querySelector('input')
  if (!input) return
  for (const name of ['id', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-description', 'aria-invalid', 'aria-required', 'tabindex', 'role', 'aria-haspopup', 'aria-expanded', 'aria-controls', 'aria-activedescendant']) {
    const value = attributes[name]
    if (value == null) input.removeAttribute(name)
    else input.setAttribute(name, String(value))
    element.removeAttribute(name)
  }
}

export const vSelectInput: FunctionDirective<HTMLElement> = (element, _binding, vnode) => {
  syncSelectInput(element, vnode.props ?? {})
}
