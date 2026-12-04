<script lang="ts">
import { reviewLessonsApi, type LessonDeck } from '../../api/review-lessons'

interface LessonPlayerController {
  show(id: string): void; refresh(): void; destroy(): void
}
interface LessonPlayerOptions {
  mode: 'embedded' | 'classroom'
  view: LessonDeck['view']
  studentName?: (id: number) => string | undefined
}
declare global {
  interface Window {
    LessonPlayer?: { mount(root: HTMLElement, deck: LessonDeck, opts: LessonPlayerOptions & {
      initialId?: string
      onShow?: (id: string) => void
    }): LessonPlayerController }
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
  sessionId: number; deck: LessonDeck; showId?: string
} & LessonPlayerOptions>()
const emit = defineEmits<{ show: [id: string] }>()
const host = ref<HTMLElement | null>(null)
let controller: LessonPlayerController | null = null

async function mount() {
  await loadPlayerAssets(props.sessionId)
  destroy()
  if (!host.value || !window.LessonPlayer) return
  controller = window.LessonPlayer.mount(host.value, props.deck, {
    mode: props.mode, view: props.view, studentName: props.studentName,
    initialId: props.showId,
    onShow: props.mode === 'embedded' ? id => emit('show', id) : undefined,
  })
}
function destroy() { controller?.destroy(); controller = null }
onMounted(() => { void mount() })
watch(() => [props.view, props.deck] as const, () => { void mount() })
watch(() => props.showId, id => { if (id) controller?.show(id) })
onBeforeUnmount(destroy)
defineExpose({
  refresh: () => controller?.refresh(),
})
</script>

<template>
  <div ref="host" class="lesson-player-host" />
</template>
