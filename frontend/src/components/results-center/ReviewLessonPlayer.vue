<script lang="ts">
import { reviewLessonsApi } from '../../api/review-lessons'

interface LessonPlayerController {
  show(id: string): void; refresh(): void; setEditable(b: boolean): void; destroy(): void
}
declare global {
  interface Window {
    LessonPlayer?: { mount(root: HTMLElement, deck: unknown, opts: Record<string, unknown>): LessonPlayerController }
    LessonPlayerDOM?: unknown
    __lpStack?: LessonPlayerController[]
  }
}

let playerAssetsPromise: Promise<void> | null = null
async function loadPlayerAssets(sessionId: number): Promise<void> {
  if (window.LessonPlayer) return
  if (playerAssetsPromise) return playerAssetsPromise
  playerAssetsPromise = (async () => {
    const katex = (await import('katex')).default
    await import('katex/dist/katex.min.css')
    ;(window as unknown as { katex: unknown }).katex = katex
    const base = reviewLessonsApi.assetUrl(sessionId, '')
    if (!document.getElementById('lesson-player-css')) {
      const link = document.createElement('link')
      link.id = 'lesson-player-css'; link.rel = 'stylesheet'
      link.href = base + 'player.css'
      document.head.appendChild(link)
    }
    for (const name of ['player_dom.js', 'player.js']) {
      if (window.LessonPlayer) break
      await new Promise<void>((resolve, reject) => {
        const s = document.createElement('script')
        s.src = base + name
        s.onload = () => resolve(); s.onerror = () => reject(new Error(`player asset ${name} 加载失败`))
        document.head.appendChild(s)
      })
    }
  })()
  return playerAssetsPromise
}
</script>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{
  sessionId: number; deck: unknown; mode: 'embedded' | 'classroom'
  view: 'chapter' | 'paper'; editable?: boolean; showId?: string
}>()
const emit = defineEmits<{ edit: [] }>()
const host = ref<HTMLElement | null>(null)
let controller: LessonPlayerController | null = null

async function mount() {
  await loadPlayerAssets(props.sessionId)
  destroy()
  if (!host.value || !window.LessonPlayer) return
  const next = window.LessonPlayer.mount(host.value, props.deck, {
    mode: props.mode, view: props.view, editable: props.editable,
    onEdit: () => emit('edit'),
  })
  controller = next
  if (props.showId) next.show(props.showId)
}
function destroy() { controller?.destroy(); controller = null }
onMounted(() => { void mount() })
watch(() => [props.view, props.deck] as const, () => { void mount() })
watch(() => props.editable, v => controller?.setEditable(!!v))
watch(() => props.showId, id => { if (id) controller?.show(id) })
onBeforeUnmount(destroy)
defineExpose({
  refresh: () => controller?.refresh(),
  show: (id: string) => controller?.show(id),
})
</script>

<template>
  <div ref="host" class="lesson-player-host" />
</template>
