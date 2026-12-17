import { computed, ref, shallowRef } from 'vue'

// 外壳只接收当前选题页的摘要，试卷与编辑上下文由原页面持有。
export interface BasketSummary {
  count: number
  limit?: number
  minutes: number
  title: string
  status: string
  warning: boolean
}

export const basketSummary = shallowRef<BasketSummary | null>(null)
export const dockPanel = ref<'tasks' | 'basket' | null>(null)
export const taskCount = ref(0)
export const assemblyBasketOpen = computed({
  get: () => dockPanel.value === 'basket',
  set: open => {
    if (open) dockPanel.value = 'basket'
    else if (dockPanel.value === 'basket') dockPanel.value = null
  },
})
