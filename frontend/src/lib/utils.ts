import type { FunctionDirective } from 'vue'
import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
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
