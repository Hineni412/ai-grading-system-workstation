import type { StatusTone } from '../StatusBadge.vue'

export const statuses = [
  { tone: 'ai', label: 'AI 初评' },
  { tone: 'teacher', label: '教师确认' },
  { tone: 'warning', label: '待复核' },
  { tone: 'danger', label: '人机冲突' },
  { tone: 'neutral', label: '未评分' },
] as const satisfies readonly { tone: StatusTone; label: string }[]

export const densities = [
  { id: 'compact', label: '紧凑', usage: '成绩与阅卷' },
  { id: 'regular', label: '标准', usage: '日常管理' },
  { id: 'reading', label: '阅读', usage: '报告与长文本' },
] as const

export type Density = typeof densities[number]['id']

export interface Example {
  name: string
  group: string
  q13: number
  q16: number
  total: number
  status: typeof statuses[number]
}

// 专用于展示的合成样本。图表、列表和抽屉均使用这组数据。
export const examples: Example[] = [
  { name: '何颂文', group: '2', q13: 8, q16: 10, total: 98, status: statuses[1] },
  { name: '唐昕怡', group: '1', q13: 7, q16: 8, total: 92, status: statuses[0] },
  { name: '乔南星', group: '2', q13: 7, q16: 11, total: 87, status: statuses[2] },
  { name: '高沐言', group: '2', q13: 8, q16: 4, total: 80, status: statuses[1] },
  { name: '顾逸辰', group: '1', q13: 6, q16: 12, total: 79, status: statuses[3] },
  { name: '陈书宁', group: '1', q13: 7, q16: 9, total: 76, status: statuses[0] },
  { name: '谢念初', group: '2', q13: 6, q16: 1, total: 70, status: statuses[1] },
  { name: '秦知远', group: '1', q13: 4, q16: 0, total: 67, status: statuses[2] },
  { name: '郑予安', group: '2', q13: 4, q16: 3, total: 58, status: statuses[3] },
  { name: '李一凡', group: '1', q13: 0, q16: 2, total: 53, status: statuses[1] },
]

export const bands = ['60 以下', '60–69', '70–79', '80–89', '90–100']
export function band(total: number) {
  return Math.min(4, Math.max(0, Math.floor(total / 10) - 5))
}
